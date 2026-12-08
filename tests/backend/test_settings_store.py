"""Settings: code defaults, validation of admin edits, and the engine config built from them."""
import dataclasses
import datetime as dt
import json
from dataclasses import asdict

import pytest

from backend.exchange.charges import DELIVERY, INTRADAY
from backend.settings import default_universe
from backend.settings_store import (
    DEFAULTS,
    AppSettings,
    Charges,
    MisTimes,
    WalletLimits,
    validate,
)
from engine.calendar import load_holidays


def test_defaults_are_the_brief_values():
    assert DEFAULTS == {
        "universe": default_universe(),
        "wallet_limits": {"min": 10000, "max": 10000000,
                          "presets": [50000, 100000, 500000, 1000000]},
        "charges": {"intraday": asdict(INTRADAY), "delivery": asdict(DELIVERY)},
        "mis_times": {"entry_cutoff": "15:00", "squareoff": "15:10"},
        "feed_enabled": True,
        "invite_days": 7,
    }
    json.dumps(DEFAULTS)


def test_field_names_are_the_setting_keys():
    assert [f.name for f in dataclasses.fields(AppSettings)] == list(DEFAULTS)


def test_to_json_round_trips_defaults():
    s = AppSettings.from_rows([])
    for key, value in DEFAULTS.items():
        assert s.to_json(key) == value
    with pytest.raises(ValueError):
        s.to_json("nope")


def test_from_rows_uses_stored_values_and_ignores_unknown_keys():
    s = AppSettings.from_rows([("invite_days", 14), ("feed_enabled", False), ("old_key", 1)])
    assert s.invite_days == 14 and s.feed_enabled is False
    assert s.mis_times == MisTimes(dt.time(15, 0), dt.time(15, 10))
    with pytest.raises(ValueError, match="invite_days"):
        AppSettings.from_rows([("invite_days", 0)])


def test_replace_with_a_validated_value():
    s = AppSettings.from_rows([])
    s2 = dataclasses.replace(s, **{"invite_days": validate("invite_days", 14)})
    assert s2.invite_days == 14 and s2.to_json("invite_days") == 14 and s.invite_days == 7


def test_validate_mis_times():
    pytest.raises(ValueError, validate, "mis_times", {"entry_cutoff": "15:20", "squareoff": "15:10"})
    for bad in ({"entry_cutoff": "09:15", "squareoff": "15:10"},
                {"entry_cutoff": "15:00", "squareoff": "15:30"},
                {"entry_cutoff": "3:00", "squareoff": "15:10"},
                {"entry_cutoff": "15:61", "squareoff": "15:10"},
                {"entry_cutoff": "15:00"},
                {"entry_cutoff": "15:00", "squareoff": "15:10", "extra": "x"},
                "15:00"):
        pytest.raises(ValueError, validate, "mis_times", bad)
    assert validate("mis_times", {"entry_cutoff": "14:30", "squareoff": "14:30"}) == \
        MisTimes(dt.time(14, 30), dt.time(14, 30))


def test_validate_wallet_limits():
    good = {"min": 1, "max": 1_000_000_000, "presets": [1, 500]}
    assert validate("wallet_limits", good) == WalletLimits(1, 1_000_000_000, (1, 500))
    for bad in ({**good, "min": 0}, {**good, "max": 1_000_000_001}, {**good, "min": 600, "max": 500},
                {**good, "presets": [2_000_000_000]}, {**good, "presets": [0]},
                {**good, "min": True}, {**good, "presets": "1"}, {"min": 1, "max": 2}):
        pytest.raises(ValueError, validate, "wallet_limits", bad)


def test_validate_universe():
    assert validate("universe", [" infy", "M&M", "BAJAJ-AUTO"]) == ("INFY", "M&M", "BAJAJ-AUTO")
    for bad in ([], ["INFY", "INFY"], ["A|B"], [""], [3], "INFY", [f"S{i}" for i in range(1001)]):
        pytest.raises(ValueError, validate, "universe", bad)
    assert len(validate("universe", [f"S{i}" for i in range(1000)])) == 1000


def test_validate_charges():
    good = {"intraday": asdict(INTRADAY), "delivery": asdict(DELIVERY)}
    assert validate("charges", good) == Charges(INTRADAY, DELIVERY)
    for bad in ({**good, "intraday": {**asdict(INTRADAY), "gst_pct": 101}},
                {**good, "delivery": {**asdict(DELIVERY), "brokerage_cap_inr": -1}},
                {**good, "delivery": {**asdict(DELIVERY), "stamp_buy_pct": "0.1"}},
                {**good, "delivery": {**asdict(DELIVERY), "stamp_buy_pct": True}},
                {"intraday": asdict(INTRADAY)},
                {**good, "intraday": {k: v for k, v in asdict(INTRADAY).items() if k != "gst_pct"}}):
        pytest.raises(ValueError, validate, "charges", bad)
    big_cap = {**good, "intraday": {**asdict(INTRADAY), "brokerage_cap_inr": 500}}
    assert validate("charges", big_cap).intraday.brokerage_cap_inr == 500


def test_validate_scalars_and_unknown_key():
    assert validate("feed_enabled", False) is False
    pytest.raises(ValueError, validate, "feed_enabled", 1)
    assert validate("invite_days", 30) == 30
    for bad in (0, 31, 7.0, True):
        pytest.raises(ValueError, validate, "invite_days", bad)
    pytest.raises(ValueError, validate, "nope", 1)


def test_app_settings_builds_engine_config():
    s = AppSettings.from_rows([])
    cfg = s.exchange_config()
    assert cfg.universe == frozenset(DEFAULTS["universe"])
    assert cfg.intraday == INTRADAY and cfg.delivery == DELIVERY
    assert (cfg.tick, cfg.slippage_pct, cfg.market_buffer_pct, cfg.stale_seconds) == \
        (0.05, 0.05, 1.0, 60)
    charges = {"intraday": {**asdict(INTRADAY), "brokerage_cap_inr": 40},
               "delivery": asdict(DELIVERY)}
    s2 = dataclasses.replace(s, universe=validate("universe", ["TCS", "INFY"]),
                             charges=validate("charges", charges))
    cfg2 = s2.exchange_config()
    assert cfg2.universe == frozenset({"TCS", "INFY"})
    assert cfg2.intraday.brokerage_cap_inr == 40 and cfg2.delivery == DELIVERY


def test_session_clock_uses_mis_times():
    holidays = load_holidays()
    s = AppSettings.from_rows([("mis_times", {"entry_cutoff": "14:45", "squareoff": "15:05"})])
    clock = s.session_clock(holidays)
    assert clock.holidays is holidays
    assert (clock.mis_entry_cutoff, clock.squareoff) == (dt.time(14, 45), dt.time(15, 5))
