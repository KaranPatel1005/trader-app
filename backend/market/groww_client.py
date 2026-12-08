"""The only file that imports the Groww SDK. PricesOnlyClient forwards an explicit allowlist of price calls.

Every SDK error is translated here: authentication and authorisation failures become TokenRejected(), anything
else becomes ProviderUnavailable(<type name>). The SDK's own message is never kept, since it can carry a token.
"""
import datetime as dt
import math

from growwapi import GrowwAPI, GrowwFeed
from growwapi.groww.exceptions import GrowwAPIAuthenticationException, GrowwAPIAuthorisationException
from pydantic import SecretStr

from backend.market.provider import ProviderUnavailable, TokenRejected

EXCHANGE_NSE = GrowwAPI.EXCHANGE_NSE
SEGMENT_CASH = GrowwAPI.SEGMENT_CASH
CANDLE_INTERVAL_MIN_1 = GrowwAPI.CANDLE_INTERVAL_MIN_1

MAX_LTP_SYMBOLS = 50


def _translated(e: Exception) -> ProviderUnavailable:
    if isinstance(e, (GrowwAPIAuthenticationException, GrowwAPIAuthorisationException)):
        return TokenRejected()
    return ProviderUnavailable(type(e).__name__)


def _is_price(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


class PricesOnlyFeed:
    """Wraps a GrowwFeed object. Only LTP subscribe, read and unsubscribe are forwarded."""

    __slots__ = ("__feed",)

    def __init__(self, feed) -> None:
        self.__feed = feed

    def __repr__(self) -> str:
        return "PricesOnlyFeed()"

    def subscribe_ltp(self, instruments: list[dict]):
        """Polling mode: no callback is passed (Decision 4)."""
        try:
            return self.__feed.subscribe_ltp(instruments)
        except Exception as e:
            raise _translated(e) from None

    def get_ltp(self) -> dict:
        try:
            return self.__feed.get_ltp()
        except Exception as e:
            raise _translated(e) from None

    def unsubscribe_ltp(self, instruments: list[dict]):
        try:
            return self.__feed.unsubscribe_ltp(instruments)
        except Exception as e:
            raise _translated(e) from None


class PricesOnlyClient:
    """Wraps a logged-in GrowwAPI object. The SDK object sits in a name-mangled slot; nothing else is exposed.

    The methods are synchronous (the SDK is) and are called only through asyncio.to_thread.
    """

    __slots__ = ("__api",)

    def __init__(self, api) -> None:
        self.__api = api

    def __repr__(self) -> str:
        return "PricesOnlyClient()"

    @staticmethod
    def login(token_value: SecretStr, totp_code: str) -> "PricesOnlyClient":
        """Mints an access token with the TOTP flow. Any SDK error becomes ProviderUnavailable(type name)."""
        try:
            access_token = GrowwAPI.get_access_token(api_key=token_value.get_secret_value(), totp=totp_code)
            api = GrowwAPI(access_token)
        except Exception as e:
            raise ProviderUnavailable(type(e).__name__) from None
        return PricesOnlyClient(api)

    def ltp(self, symbols: list[str]) -> dict[str, float]:
        """Last prices for at most 50 NSE cash symbols, keyed by the bare symbol. Missing or non-numeric
        values are left out."""
        if len(symbols) > MAX_LTP_SYMBOLS:
            raise ValueError(f"at most {MAX_LTP_SYMBOLS} symbols per LTP call")
        if not symbols:
            return {}
        try:
            data = self.__api.get_ltp(segment=SEGMENT_CASH,
                                      exchange_trading_symbols=tuple(f"NSE_{s}" for s in symbols))
        except Exception as e:
            raise _translated(e) from None
        if not isinstance(data, dict):
            raise ProviderUnavailable("BadResponse")
        out: dict[str, float] = {}
        if len(symbols) == 1 and _is_price(data.get("ltp")):
            out[symbols[0]] = float(data["ltp"])
        for s in symbols:
            v = data.get(f"NSE_{s}")
            if _is_price(v):
                out[s] = float(v)
        return out

    def quote(self, symbol: str) -> dict:
        try:
            return self.__api.get_quote(exchange=EXCHANGE_NSE, segment=SEGMENT_CASH, trading_symbol=symbol)
        except Exception as e:
            raise _translated(e) from None

    def candles(self, symbol: str, day: dt.date) -> list[list]:
        """1-minute rows [ts, o, h, l, c, v, oi] for the session of `day`, as the SDK returns them."""
        try:
            return self.__api.get_historical_candles(
                exchange=EXCHANGE_NSE, segment=SEGMENT_CASH, groww_symbol=f"NSE-{symbol}",
                start_time=f"{day} 09:15:00", end_time=f"{day} 15:30:00",
                candle_interval=CANDLE_INTERVAL_MIN_1)["candles"]
        except Exception as e:
            raise _translated(e) from None

    def exchange_token(self, symbol: str) -> str:
        try:
            return str(self.__api.get_instrument_by_exchange_and_trading_symbol(
                exchange=EXCHANGE_NSE, trading_symbol=symbol)["exchange_token"])
        except Exception as e:
            raise _translated(e) from None

    def make_feed(self) -> PricesOnlyFeed:
        try:
            return PricesOnlyFeed(GrowwFeed(self.__api))
        except Exception as e:
            raise _translated(e) from None
