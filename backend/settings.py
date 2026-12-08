"""Backend settings, read from the environment and .env. Secrets are SecretStr."""
import datetime as dt
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_UNIVERSE_FILE = Path(__file__).parent / "data" / "nifty100.txt"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: SecretStr | None = None
    test_database_url: SecretStr | None = None
    supabase_url: str | None = None
    supabase_secret_key: SecretStr | None = None
    web_origin: str = "http://localhost:3000"
    public_url: str | None = None
    feed: Literal["fake"] = "fake"
    dev_clock_start: dt.datetime | None = None
    fake_tick_seconds: float = 2.0
    ws_auth_timeout: float = 5.0

    @field_validator("dev_clock_start")
    @classmethod
    def _must_be_aware(cls, v: dt.datetime | None) -> dt.datetime | None:
        if v is not None and v.utcoffset() is None:
            raise ValueError("DEV_CLOCK_START needs a UTC offset, e.g. 2026-12-08T10:00:00+05:30")
        return v

    def require(self, *fields: str) -> None:
        """Raise naming every field that is unset, empty or only whitespace (SecretStr too)."""
        def blank(value) -> bool:
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            return value is None or (isinstance(value, str) and not value.strip())

        missing = [f.upper() for f in fields if blank(getattr(self, f))]
        if missing:
            raise RuntimeError(f"Missing setting(s) in .env: {', '.join(missing)}")


def default_universe() -> list[str]:
    return [s for s in _UNIVERSE_FILE.read_text().splitlines() if s.strip()]
