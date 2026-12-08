"""The only file that imports the Groww SDK. PricesOnlyClient forwards an explicit allowlist of price calls."""
from growwapi import GrowwAPI
from pydantic import SecretStr

from backend.market.provider import ProviderUnavailable


class PricesOnlyClient:
    """Wraps a logged-in GrowwAPI object. The SDK object sits in a name-mangled slot; nothing else is exposed."""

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
