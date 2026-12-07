"""Per-leg charges for the practice exchange. Pure functions, no I/O.

Side is compared by value so this module needs no import from models
(models imports the rate tables from here).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Rates:
    brokerage_pct: float
    brokerage_cap_inr: float
    stt_buy_pct: float
    stt_sell_pct: float
    exchange_txn_pct: float
    sebi_per_crore_inr: float
    stamp_buy_pct: float
    gst_pct: float


INTRADAY = Rates(0.03, 20, 0.0, 0.025, 0.00297, 10, 0.003, 18)
DELIVERY = Rates(0.0, 0, 0.1, 0.1, 0.00297, 10, 0.015, 18)


def leg_charges(side, qty: int, price: float, rates: Rates) -> dict:
    """Charges for one order leg (a single BUY or SELL fill)."""
    is_buy = side == "BUY"
    value = qty * price
    if rates.brokerage_cap_inr == 0:
        brokerage = 0.0
    else:
        brokerage = min(rates.brokerage_cap_inr, value * rates.brokerage_pct / 100.0)
    stt = value * (rates.stt_buy_pct if is_buy else rates.stt_sell_pct) / 100.0
    txn = value * rates.exchange_txn_pct / 100.0
    sebi = value * rates.sebi_per_crore_inr / 1e7
    stamp = value * rates.stamp_buy_pct / 100.0 if is_buy else 0.0
    gst = (brokerage + txn + sebi) * rates.gst_pct / 100.0
    total = brokerage + stt + txn + sebi + stamp + gst
    return {"brokerage": round(brokerage, 2), "stt": round(stt, 2), "exchange_txn": round(txn, 2),
            "sebi": round(sebi, 2), "stamp": round(stamp, 2), "gst": round(gst, 2),
            "total": round(total, 2)}
