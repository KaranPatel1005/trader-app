from backend.exchange.rules import on_tick, buy_fill, sell_fill, stop_triggered, limit_fill
from backend.exchange.models import Side

def test_tick_validation():
    assert on_tick(100.10) and on_tick(100.15) and on_tick(3905.0) and on_tick(0.1 + 0.2 + 99.7)
    assert not on_tick(100.07)

def test_fill_prices_go_against_the_user():
    assert buy_fill(500.0, 0.05, 0.05) == 500.25
    assert sell_fill(500.0, 0.05, 0.05) == 499.75
    assert buy_fill(3133.0, 0.05, 0.05) == 3134.6      # 3134.5665 rounded up to the tick
    assert sell_fill(3097.7, 0.05, 0.05) == 3096.15    # same as the robot's TIMKEN stop fill

def test_triggers_and_limits():
    assert stop_triggered(Side.SELL, 490.0, 490.0) and not stop_triggered(Side.SELL, 490.0, 490.05)
    assert stop_triggered(Side.BUY, 510.0, 510.0) and not stop_triggered(Side.BUY, 510.0, 509.95)
    assert limit_fill(Side.BUY, 500.0, 499.5) == 499.5 and limit_fill(Side.BUY, 500.0, 500.05) is None
    assert limit_fill(Side.SELL, 530.0, 531.0) == 531.0 and limit_fill(Side.SELL, 530.0, 529.95) is None


def test_on_tick_rejects_junk_and_sub_tick_prices():
    for bad in (1e-7, float("nan"), float("inf"), True, "100", 0.0, -1.0):
        assert not on_tick(bad)
    assert on_tick(3890.0000009) and on_tick(0.05)


def test_on_tick_huge_values_do_not_raise():
    assert not on_tick(1e308)
    assert not on_tick(10**400)


def test_fill_prices_never_drop_below_one_tick():
    assert sell_fill(0.05, 0.05, 0.05) == 0.05
    assert buy_fill(0.05, 0.05, 0.05) == 0.1
