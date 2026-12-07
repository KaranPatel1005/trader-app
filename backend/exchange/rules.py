"""Pure pricing rules for the practice exchange."""
import math

from engine.nsecore import round_down_tick, round_up_tick

from backend.exchange.models import Side


def on_tick(price: float, tick: float = 0.05) -> bool:
    try:
        if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price):
            return False
        if price < tick - 1e-6:
            return False
        n = price / tick
        return abs(n - round(n)) * tick < 1e-6
    except OverflowError:
        return False


def buy_fill(ltp: float, slippage_pct: float, tick: float) -> float:
    return max(tick, round_up_tick(ltp * (1 + slippage_pct / 100), tick))


def sell_fill(ltp: float, slippage_pct: float, tick: float) -> float:
    """Never below one tick, so shares never leave for 0."""
    return max(tick, round_down_tick(ltp * (1 - slippage_pct / 100), tick))


def stop_triggered(side: Side, trigger: float, ltp: float) -> bool:
    return ltp >= trigger if side == Side.BUY else ltp <= trigger


def limit_fill(side: Side, limit: float, ltp: float) -> float | None:
    if side == Side.BUY:
        return min(limit, ltp) if ltp <= limit else None
    return max(limit, ltp) if ltp >= limit else None
