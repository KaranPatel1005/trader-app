"""Backend settings, read from the environment and .env. Secrets are SecretStr."""
import datetime as dt
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator, model_validator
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
    feed: Literal["fake", "groww"] = "fake"
    dev_clock_start: dt.datetime | None = None
    fake_tick_seconds: float = 2.0
    ws_auth_timeout: float = 5.0
    log_dir: Path = Path.home() / "Library/Logs/TraderApp"
    tunnel_metrics_url: str = "http://127.0.0.1:20241"
    groww_tick_seconds: float = 1.0

    @field_validator("dev_clock_start")
    @classmethod
    def _must_be_aware(cls, v: dt.datetime | None) -> dt.datetime | None:
        if v is not None and v.utcoffset() is None:
            raise ValueError("DEV_CLOCK_START needs a UTC offset, e.g. 2026-12-08T10:00:00+05:30")
        return v

    @field_validator("log_dir", mode="before")
    @classmethod
    def _log_dir_absolute(cls, v):
        """'~' is expanded; an empty or relative LOG_DIR is refused (launchd resolves no relative path)."""
        if v is None or not str(v).strip():
            raise ValueError("LOG_DIR must be an absolute path (or start with ~/), not empty")
        path = Path(str(v).strip()).expanduser()
        if not path.is_absolute():
            raise ValueError("LOG_DIR must be an absolute path (or start with ~/)")
        return path

    @model_validator(mode="after")
    def _groww_needs_real_clock(self) -> "Settings":
        if self.feed == "groww" and self.dev_clock_start is not None:
            raise ValueError("FEED=groww cannot run with DEV_CLOCK_START")
        return self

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
