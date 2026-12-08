"""The only file that imports the Groww SDK. PricesOnlyClient forwards an explicit allowlist of price calls.

Every SDK error is translated here: authentication and authorisation failures become TokenRejected(), anything
else becomes ProviderUnavailable(<type name>). The SDK's own message is never kept, since it can carry a token:
the new error is built inside `except` and raised after the block, so it has no __context__ or __cause__ that
leads back to the SDK exception, its message or its frames.

Neither wrapper can be pickled or copied, so the SDK object cannot leave its slot that way either.
"""
import asyncio
import datetime as dt
import math

from growwapi import GrowwAPI, GrowwFeed
from growwapi.groww.exceptions import (GrowwAPIAuthenticationException, GrowwAPIAuthorisationException,
                                       GrowwAPIException)
from pydantic import SecretStr

from backend.market.provider import ProviderUnavailable, TokenRejected

EXCHANGE_NSE = GrowwAPI.EXCHANGE_NSE
SEGMENT_CASH = GrowwAPI.SEGMENT_CASH
CANDLE_INTERVAL_MIN_1 = GrowwAPI.CANDLE_INTERVAL_MIN_1

MAX_LTP_SYMBOLS = 50
CALL_TIMEOUT = 10  # seconds, passed to every SDK data call that takes a timeout (the SDK default is none)
FEED_CLOSE_TIMEOUT = 5  # seconds to wait for a feed's socket to close

# Error codes that mean the access token is no good. "401"/"403" are what the SDK's own auth exceptions carry;
# GA005 ("User not authorised to perform this operation") is the documented FAILURE-envelope code, which the
# SDK raises as a plain GrowwAPIException before it looks at the HTTP status.
TOKEN_REJECTED_CODES = frozenset({"401", "403", "GA005"})


def _translated(e: Exception) -> ProviderUnavailable:
    if isinstance(e, (GrowwAPIAuthenticationException, GrowwAPIAuthorisationException)):
        return TokenRejected()
    if isinstance(e, GrowwAPIException) and str(getattr(e, "code", "")) in TOKEN_REJECTED_CODES:
        return TokenRejected()
    return ProviderUnavailable(type(e).__name__)


def _is_price(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


class _NoCopy:
    """Refuses pickling and copying: the default slot support would hand out the SDK object."""

    __slots__ = ()

    def __getstate__(self):
        raise TypeError(f"{type(self).__name__} cannot be pickled or copied")

    def __reduce__(self):
        raise TypeError(f"{type(self).__name__} cannot be pickled or copied")

    def __reduce_ex__(self, protocol):
        raise TypeError(f"{type(self).__name__} cannot be pickled or copied")

    def __copy__(self):
        raise TypeError(f"{type(self).__name__} cannot be pickled or copied")

    def __deepcopy__(self, memo):
        raise TypeError(f"{type(self).__name__} cannot be pickled or copied")


class PricesOnlyFeed(_NoCopy):
    """Wraps a GrowwFeed object. Only LTP subscribe, read and unsubscribe are forwarded, plus close() to tear
    it down."""

    __slots__ = ("__feed", "__closed")

    def __init__(self, feed) -> None:
        self.__feed = feed
        self.__closed = False

    def __repr__(self) -> str:
        return "PricesOnlyFeed()"

    def close(self) -> None:
        """Releases the feed's socket, thread and the feed object itself. Idempotent.

        In growwapi 1.5.0 each GrowwFeed registers its NatsClient in the class-level dict GrowwFeed._nats_clients
        under a per-instance key, and nothing ever removes it. That client's callback keeps the feed alive, and its
        event loop runs forever on a daemon thread with the socket open. So this method removes the entry, closes
        the NATS connection on the client's own loop (bounded wait), and stops that loop, which ends the thread.
        """
        if self.__closed:
            return
        self.__closed = True
        err = None
        try:
            GrowwFeed._nats_clients.pop(self.__feed._client_key, None)
            done = asyncio.run_coroutine_threadsafe(self.__feed._nats_client._socket.close(),
                                                    self.__feed._nats_client._loop)
            try:
                done.result(timeout=FEED_CLOSE_TIMEOUT)
            finally:
                done.cancel()
        except Exception as e:
            err = _translated(e)
        try:
            self.__feed._nats_client._loop.call_soon_threadsafe(self.__feed._nats_client._loop.stop)
        except Exception as e:
            err = err or _translated(e)
        if err is not None:
            raise err

    def subscribe_ltp(self, instruments: list[dict]):
        """Polling mode: no callback is passed (Decision 4)."""
        try:
            return self.__feed.subscribe_ltp(instruments)
        except Exception as e:
            err = _translated(e)
        raise err

    def get_ltp(self) -> dict:
        try:
            return self.__feed.get_ltp()
        except Exception as e:
            err = _translated(e)
        raise err

    def unsubscribe_ltp(self, instruments: list[dict]):
        try:
            return self.__feed.unsubscribe_ltp(instruments)
        except Exception as e:
            err = _translated(e)
        raise err


class PricesOnlyClient(_NoCopy):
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
            err = ProviderUnavailable(type(e).__name__)
        else:
            return PricesOnlyClient(api)
        # Clear the secrets from this frame, which the raised error's traceback keeps.
        token_value = totp_code = access_token = None  # noqa: F841
        raise err

    def ltp(self, symbols: list[str]) -> dict[str, float]:
        """Last prices for at most 50 NSE cash symbols, keyed by the bare symbol. Missing or non-numeric
        values are left out."""
        if len(symbols) > MAX_LTP_SYMBOLS:
            raise ValueError(f"at most {MAX_LTP_SYMBOLS} symbols per LTP call")
        if not symbols:
            return {}
        try:
            data = self.__api.get_ltp(segment=SEGMENT_CASH,
                                      exchange_trading_symbols=tuple(f"NSE_{s}" for s in symbols),
                                      timeout=CALL_TIMEOUT)
        except Exception as e:
            err = _translated(e)
        else:
            err = None
        if err is not None:
            raise err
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
            return self.__api.get_quote(exchange=EXCHANGE_NSE, segment=SEGMENT_CASH, trading_symbol=symbol,
                                        timeout=CALL_TIMEOUT)
        except Exception as e:
            err = _translated(e)
        raise err

    def candles(self, symbol: str, day: dt.date) -> list[list]:
        """1-minute rows [ts, o, h, l, c, v, oi] for the session of `day`, as the SDK returns them."""
        try:
            return self.__api.get_historical_candles(
                exchange=EXCHANGE_NSE, segment=SEGMENT_CASH, groww_symbol=f"NSE-{symbol}",
                start_time=f"{day} 09:15:00", end_time=f"{day} 15:30:00",
                candle_interval=CANDLE_INTERVAL_MIN_1, timeout=CALL_TIMEOUT)["candles"]
        except Exception as e:
            err = _translated(e)
        raise err

    def exchange_token(self, symbol: str) -> str:
        """The SDK method takes no timeout (it downloads the instrument list once); callers bound it."""
        try:
            return str(self.__api.get_instrument_by_exchange_and_trading_symbol(
                exchange=EXCHANGE_NSE, trading_symbol=symbol)["exchange_token"])
        except Exception as e:
            err = _translated(e)
        raise err

    def make_feed(self) -> PricesOnlyFeed:
        try:
            return PricesOnlyFeed(GrowwFeed(self.__api))
        except Exception as e:
            err = _translated(e)
        raise err
