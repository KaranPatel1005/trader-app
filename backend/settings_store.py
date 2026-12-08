"""App settings: code defaults, the settings table, and validation of admin edits.

DEFAULTS is the only source of default values; `load_settings` inserts any missing key at
startup. AppSettings holds the parsed values, one field per settings key, so an edit is
`dataclasses.replace(settings, **{key: validate(key, value)})` and `to_json(key)` gives back
the value to store.
"""
import dataclasses
import datetime as dt
import math
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from backend.exchange.charges import DELIVERY, INTRADAY, Rates
from backend.exchange.models import ExchangeConfig
from backend.settings import default_universe
from engine.calendar import SessionClock

DEFAULTS: dict = {
    "universe": default_universe(),
    "wallet_limits": {"min": 10000, "max": 10000000, "presets": [50000, 100000, 500000, 1000000]},
    "charges": {"intraday": asdict(INTRADAY), "delivery": asdict(DELIVERY)},
    "mis_times": {"entry_cutoff": "15:00", "squareoff": "15:10"},
    "feed_enabled": True,
    "invite_days": 7,
}

_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9&-]{0,19}")
_HHMM = re.compile(r"\d{2}:\d{2}")
_MARKET_OPEN, _MARKET_CLOSE = dt.time(9, 15), dt.time(15, 30)
_WALLET_CAP = 1_000_000_000
_RATE_FIELDS = tuple(f.name for f in dataclasses.fields(Rates))


@dataclass(frozen=True)
class WalletLimits:
    min: int | float
    max: int | float
    presets: tuple[int | float, ...]


@dataclass(frozen=True)
class Charges:
    intraday: Rates
    delivery: Rates


@dataclass(frozen=True)
class MisTimes:
    entry_cutoff: dt.time
    squareoff: dt.time


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _exact_keys(value, keys: tuple[str, ...], what: str) -> dict:
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError(f"{what} needs exactly: {', '.join(keys)}")
    return value


def _universe(value) -> tuple[str, ...]:
    if not isinstance(value, list) or not 1 <= len(value) <= 1000:
        raise ValueError("Universe must be a list of 1 to 1000 symbols")
    cleaned = []
    for s in value:
        sym = s.strip().upper() if isinstance(s, str) else None
        if sym is None or not _SYMBOL.fullmatch(sym):
            raise ValueError(f"Not a valid symbol: {s!r}")
        cleaned.append(sym)
    if len(set(cleaned)) != len(cleaned):
        raise ValueError("Universe has duplicate symbols")
    return tuple(cleaned)


def _wallet_limits(value) -> WalletLimits:
    v = _exact_keys(value, ("min", "max", "presets"), "Wallet limits")
    lo, hi, presets = v["min"], v["max"], v["presets"]
    if not (_is_number(lo) and _is_number(hi) and 1 <= lo <= hi <= _WALLET_CAP):
        raise ValueError(f"Wallet limits need 1 ≤ min ≤ max ≤ {_WALLET_CAP:,}")
    if not isinstance(presets, list) or not all(_is_number(p) and lo <= p <= hi for p in presets):
        raise ValueError("Every preset must be a number between min and max")
    return WalletLimits(lo, hi, tuple(presets))


def _rates(value, what: str) -> Rates:
    v = _exact_keys(value, _RATE_FIELDS, f"{what} charges")
    for name in _RATE_FIELDS:
        x = v[name]
        if not _is_number(x) or x < 0:
            raise ValueError(f"{what} {name} must be a number ≥ 0")
        if name.endswith("_pct") and x > 100:
            raise ValueError(f"{what} {name} must be at most 100")
    return Rates(**{name: v[name] for name in _RATE_FIELDS})


def _charges(value) -> Charges:
    v = _exact_keys(value, ("intraday", "delivery"), "Charges")
    return Charges(_rates(v["intraday"], "Intraday"), _rates(v["delivery"], "Delivery"))


def _hhmm(value, name: str) -> dt.time:
    if not isinstance(value, str) or not _HHMM.fullmatch(value):
        raise ValueError(f"{name} must be a time as HH:MM")
    try:
        return dt.time(int(value[:2]), int(value[3:]))
    except ValueError:
        raise ValueError(f"{name} must be a time as HH:MM") from None


def _mis_times(value) -> MisTimes:
    v = _exact_keys(value, ("entry_cutoff", "squareoff"), "Intraday times")
    cutoff, squareoff = _hhmm(v["entry_cutoff"], "entry_cutoff"), _hhmm(v["squareoff"], "squareoff")
    if not _MARKET_OPEN < cutoff <= squareoff < _MARKET_CLOSE:
        raise ValueError("Intraday times need 09:15 < entry cutoff ≤ square-off < 15:30")
    return MisTimes(cutoff, squareoff)


def _feed_enabled(value) -> bool:
    if not isinstance(value, bool):
        raise ValueError("feed_enabled must be true or false")
    return value


def _invite_days(value) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 30:
        raise ValueError("Invite days must be a whole number from 1 to 30")
    return value


_VALIDATORS = {
    "universe": _universe,
    "wallet_limits": _wallet_limits,
    "charges": _charges,
    "mis_times": _mis_times,
    "feed_enabled": _feed_enabled,
    "invite_days": _invite_days,
}


def validate(key: str, value) -> object:
    """The cleaned value for `key` (the AppSettings field type), or ValueError with the message
    shown to the admin."""
    check = _VALIDATORS.get(key)
    if check is None:
        raise ValueError(f"Unknown setting: {key}")
    return check(value)


@dataclass(frozen=True)
class AppSettings:
    universe: tuple[str, ...]
    wallet_limits: WalletLimits
    charges: Charges
    mis_times: MisTimes
    feed_enabled: bool
    invite_days: int

    @classmethod
    def from_rows(cls, rows: Iterable[tuple[str, object]]) -> AppSettings:
        """Parse (key, value) rows; a missing key takes its default, an unknown key is ignored.
        A stored value that fails validation raises ValueError naming the key."""
        values = dict(DEFAULTS)
        values.update((k, v) for k, v in rows if k in DEFAULTS)
        parsed = {}
        for key, value in values.items():
            try:
                parsed[key] = validate(key, value)
            except ValueError as e:
                raise ValueError(f"Setting {key!r} is invalid: {e}") from None
        return cls(**parsed)

    def to_json(self, key: str):
        """The JSON-safe value stored in the settings table for `key`."""
        if key == "universe":
            return list(self.universe)
        if key == "wallet_limits":
            w = self.wallet_limits
            return {"min": w.min, "max": w.max, "presets": list(w.presets)}
        if key == "charges":
            return {"intraday": asdict(self.charges.intraday),
                    "delivery": asdict(self.charges.delivery)}
        if key == "mis_times":
            m = self.mis_times
            return {"entry_cutoff": m.entry_cutoff.strftime("%H:%M"),
                    "squareoff": m.squareoff.strftime("%H:%M")}
        if key in ("feed_enabled", "invite_days"):
            return getattr(self, key)
        raise ValueError(f"Unknown setting: {key}")

    def exchange_config(self) -> ExchangeConfig:
        return ExchangeConfig(universe=frozenset(self.universe),
                              intraday=self.charges.intraday, delivery=self.charges.delivery)

    def session_clock(self, holidays: dict[str, str]) -> SessionClock:
        return SessionClock(holidays, mis_entry_cutoff=self.mis_times.entry_cutoff,
                            squareoff=self.mis_times.squareoff)


async def load_settings(conn: AsyncConnection) -> AppSettings:
    """Insert any missing DEFAULTS key (an existing row is never overwritten), then read all."""
    async with conn.cursor() as cur:
        await cur.executemany(
            "insert into settings (key, value) values (%s, %s) on conflict (key) do nothing",
            [(key, Jsonb(value)) for key, value in DEFAULTS.items()])
        await cur.execute("select key, value from settings")
        return AppSettings.from_rows(await cur.fetchall())
