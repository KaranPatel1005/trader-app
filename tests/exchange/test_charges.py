from engine import nsecore
from backend.exchange.charges import leg_charges, INTRADAY, DELIVERY
from backend.exchange.models import Side

def test_intraday_legs_match_nsecore_round_trip():
    cfg = nsecore.load_config("/nonexistent.json")
    for qty, b, s in [(10, 500.0, 510.0), (15, 3133.1, 3096.15), (9, 5462.75, 5445.75)]:
        legs = leg_charges(Side.BUY, qty, b, INTRADAY)["total"] + leg_charges(Side.SELL, qty, s, INTRADAY)["total"]
        assert abs(legs - nsecore.intraday_costs(qty, b, s, cfg)["total"]) <= 0.02

def test_delivery_buy_leg():
    c = leg_charges(Side.BUY, 10, 500.0, DELIVERY)
    assert c["brokerage"] == 0 and c["stt"] == 5.0 and c["stamp"] == 0.75 and c["total"] == 5.93

def test_brokerage_cap():
    assert leg_charges(Side.BUY, 1000, 3000.0, INTRADAY)["brokerage"] == 20
