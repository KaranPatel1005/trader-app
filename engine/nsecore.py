"""Shared core for the NSE trader skills: IST clock, NSE calendar, Yahoo bars,
config, tick rounding, Indian number format and intraday cost estimates.

Standard library only. Every skill script adds this folder to sys.path.
"""
import datetime
import gzip
import hashlib
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
UA = "Mozilla/5.0 (compatible; nse-trader/1.0)"

PRE_OPEN = datetime.time(9, 0)
OPEN = datetime.time(9, 15)
CLOSE = datetime.time(15, 30)
SESSION_BARS_5M = 75  # 9:15 to 15:30 in 5-minute bars

# NSE equity (CM) trading holidays 2026, from nseindia.com/api/holiday-master
# (read 2026-11-04). Weekend dates are listed by NSE too; they change nothing.
# `alerts.py holidays --refresh` fetches the live list into trader/state.
HOLIDAYS_2026 = {
    "2026-01-15": "Municipal Corporation Election - Maharashtra",
    "2026-01-26": "Republic Day",
    "2026-02-15": "Mahashivratri",
    "2026-03-03": "Holi",
    "2026-03-21": "Id-Ul-Fitr (Ramadan Eid)",
    "2026-03-26": "Shri Ram Navami",
    "2026-03-31": "Shri Mahavir Jayanti",
    "2026-04-03": "Good Friday",
    "2026-04-14": "Dr. Baba Saheb Ambedkar Jayanti",
    "2026-05-01": "Maharashtra Day",
    "2026-05-28": "Bakri Id",
    "2026-06-26": "Muharram",
    "2026-08-15": "Independence Day",
    "2026-09-14": "Ganesh Chaturthi",
    "2026-10-02": "Mahatma Gandhi Jayanti",
    "2026-10-20": "Dussehra",
    "2026-11-08": "Diwali Laxmi Pujan (Muhurat trading session only)",
    "2026-11-10": "Diwali-Balipratipada",
    "2026-11-24": "Prakash Gurpurb Sri Guru Nanak Dev",
    "2026-12-25": "Christmas",
}

DEFAULT_CONFIG = {
    "capital_inr": 100000,
    "cash_buffer_pct": 10,
    "max_loss_per_trade_inr": 1000,
    "max_position_pct": 80,
    "max_order_inr": 90000,
    "min_order_inr": 500,
    "max_daily_loss_inr": 3000,
    "max_trades_per_day": 3,
    "max_orders_per_day": 10,
    "min_reward_risk": 1.0,
    "require_stop": True,
    "no_entries_before": "09:30",
    "no_entries_after": "14:30",
    "flat_by": "15:10",
    "product": "MIS",
    "exchange": "NSE",
    "stop_order_type": "SL-M",
    "sl_limit_buffer_pct": 0.5,
    "allow_leverage": False,
    "allow_short": False,
    "blocked": [],
    "paper": True,
    "broker": "manual",
    "tick_size": 0.05,
    "include_costs": True,
    # Estimated intraday equity charges. Check your broker's calculator; rates change.
    "costs": {
        "brokerage_pct": 0.03,
        "brokerage_cap_inr": 20,
        "stt_sell_pct": 0.025,
        "exchange_txn_pct": 0.00297,
        "sebi_per_crore_inr": 10,
        "stamp_buy_pct": 0.003,
        "gst_pct": 18,
    },
}


# ---------------------------------------------------------------- paths & files

def trader_dir():
    return os.environ.get("TRADER_DIR", os.path.join(os.getcwd(), "trader"))


def tpath(*parts):
    return os.path.join(trader_dir(), *parts)


def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def write_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def load_config(path=None):
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    user = read_json(path or tpath("config.json"), {}) or {}
    for k, v in user.items():
        if k == "costs" and isinstance(v, dict):
            cfg["costs"].update(v)
        elif not k.startswith("_"):
            cfg[k] = v
    return cfg


def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()[:16]


# ---------------------------------------------------------------- clock & calendar

def now_ist(override=None):
    """The time in India. `override` is "YYYY-MM-DD HH:MM" in IST, for replays and tests."""
    if override:
        return datetime.datetime.strptime(override, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
    return datetime.datetime.now(IST)


def parse_hhmm(s):
    h, m = s.split(":")
    return datetime.time(int(h), int(m))


def holidays():
    """Holiday map: the live NSE list if it was refreshed, else the built-in 2026 list."""
    h = dict(HOLIDAYS_2026)
    cached = read_json(tpath("state", "nse_holidays.json"), None)
    if cached and isinstance(cached.get("holidays"), dict):
        h.update(cached["holidays"])
    return h


def known_years():
    return sorted({int(d[:4]) for d in holidays()})


def is_trading_day(day):
    if day.weekday() >= 5:
        return False
    return day.isoformat() not in holidays()


def day_status(day):
    """(trading?, reason)."""
    if day.weekday() >= 5:
        return False, "weekend"
    name = holidays().get(day.isoformat())
    if name:
        return False, "NSE holiday: %s" % name
    return True, "trading day"


def calendar_note(day):
    if day.year not in known_years():
        return "Holiday list for %d is not loaded: run `alerts.py holidays --refresh`." % day.year
    return None


def market_status(now):
    """One of: closed (weekend/holiday), pre-open, before-open, open, after-close."""
    ok, why = day_status(now.date())
    if not ok:
        return "closed", why
    t = now.time()
    if t < PRE_OPEN:
        return "before-open", "pre-open starts 09:00 IST"
    if t < OPEN:
        return "pre-open", "pre-open session; continuous trading starts 09:15 IST"
    if t < CLOSE:
        return "open", "regular session 09:15-15:30 IST"
    return "after-close", "closed at 15:30 IST"


def next_open(now):
    day = now.date()
    if now.time() >= OPEN:
        day += datetime.timedelta(days=1)
    for _ in range(30):
        if is_trading_day(day):
            return datetime.datetime.combine(day, OPEN, IST)
        day += datetime.timedelta(days=1)
    return None


# ---------------------------------------------------------------- symbols & data

def yahoo_symbol(sym):
    """RELIANCE -> RELIANCE.NS; keeps .NS/.BO; uppercases."""
    s = sym.strip().upper()
    if s.endswith(".NS") or s.endswith(".BO") or s.startswith("^"):
        return s
    return s + ".NS"


def nse_symbol(sym):
    s = sym.strip().upper()
    for suf in (".NS", ".BO"):
        if s.endswith(suf):
            return s[: -len(suf)]
    return s


def http_get(url, timeout=20, headers=None, retries=1):
    hdrs = {"User-Agent": UA, "Accept": "*/*"}
    hdrs.update(headers or {})
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    data = gzip.decompress(data)
                return data
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 429 and attempt < retries:
                time.sleep(5)
                continue
            raise
        except urllib.error.URLError as e:
            last = e
            if attempt < retries:
                time.sleep(2)
                continue
            raise
    raise last


def yahoo_json(path_and_query):
    """GET a Yahoo finance path from query2, falling back to query1."""
    err = None
    for host in ("query2", "query1"):
        try:
            return json.loads(http_get("https://%s.finance.yahoo.com%s" % (host, path_and_query)))
        except Exception as e:  # noqa: BLE001 - report the last one
            err = e
            time.sleep(0.5)
    raise RuntimeError("Yahoo did not answer: %s" % err)


def fetch_chart(sym, rng="1d", interval="5m", offline=None):
    """Yahoo v8 chart JSON. `offline` is a saved .json/.json.gz file or a folder of <SYMBOL>.json."""
    if offline:
        path = offline
        if os.path.isdir(offline):
            for cand in (yahoo_symbol(sym), nse_symbol(sym)):
                for ext in (".json", ".json.gz"):
                    p = os.path.join(offline, cand + ext)
                    if os.path.exists(p):
                        path = p
                        break
        return read_json(path)
    q = urllib.parse.urlencode({"range": rng, "interval": interval, "includePrePost": "false"})
    return yahoo_json("/v8/finance/chart/%s?%s" % (urllib.parse.quote(yahoo_symbol(sym)), q))


def fetch_spark(symbols, rng="1d", interval="5m"):
    """Yahoo v7 spark for up to 20 symbols: {symbol: {meta, timestamp, close}}."""
    q = urllib.parse.urlencode({"symbols": ",".join(symbols), "range": rng, "interval": interval})
    j = yahoo_json("/v7/finance/spark?%s" % q)
    out = {}
    for r in (j.get("spark") or {}).get("result") or []:
        resp = (r.get("response") or [None])[0]
        if not resp:
            continue
        closes = (((resp.get("indicators") or {}).get("quote") or [{}])[0]).get("close") or []
        out[r["symbol"]] = {"meta": resp.get("meta", {}), "timestamp": resp.get("timestamp") or [],
                            "close": closes}
    return out


class Bar(object):
    __slots__ = ("t", "o", "h", "l", "c", "v")

    def __init__(self, t, o, h, l, c, v):
        self.t, self.o, self.h, self.l, self.c, self.v = t, o, h, l, c, v

    def __repr__(self):
        return "Bar(%s o=%.2f h=%.2f l=%.2f c=%.2f v=%s)" % (self.t.strftime("%m-%d %H:%M"),
                                                              self.o, self.h, self.l, self.c, self.v)


def chart_meta(chart):
    res = ((chart or {}).get("chart") or {}).get("result") or []
    return res[0].get("meta", {}) if res else {}


def parse_bars(chart, interval_min=5):
    """Bars in IST, on the session grid (9:15 + k*interval), nulls dropped."""
    res = ((chart or {}).get("chart") or {}).get("result") or []
    if not res:
        return []
    r = res[0]
    ts = r.get("timestamp") or []
    q = ((r.get("indicators") or {}).get("quote") or [{}])[0]
    out = []
    for i, t in enumerate(ts):
        try:
            o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
            v = (q.get("volume") or [0] * len(ts))[i] or 0
        except (KeyError, IndexError):
            continue
        if None in (o, h, l, c):
            continue
        dt = datetime.datetime.fromtimestamp(t, IST)
        if interval_min < 1440:
            mins = (dt.hour * 60 + dt.minute) - (9 * 60 + 15)
            if dt.second or mins < 0 or mins % interval_min or dt.time() >= CLOSE:
                continue  # the live tick or something off the grid
        out.append(Bar(dt, round(float(o), 2), round(float(h), 2), round(float(l), 2), round(float(c), 2), int(v)))
    return out


def closed_bars(bars, now, interval_min=5):
    """Only bars that have finished by `now`."""
    step = datetime.timedelta(minutes=interval_min)
    return [b for b in bars if b.t + step <= now]


def by_session(bars):
    days = {}
    for b in bars:
        days.setdefault(b.t.date(), []).append(b)
    return days


def opening_range(day_bars, or_minutes=15, interval_min=5):
    """(high, low, bars) of the first `or_minutes`, or None if any range bar is missing."""
    need = or_minutes // interval_min
    start = datetime.datetime.combine(day_bars[0].t.date(), OPEN, IST) if day_bars else None
    rng = [b for b in day_bars if b.t < start + datetime.timedelta(minutes=or_minutes)]
    if len(rng) != need or rng[0].t != start:
        return None
    return max(b.h for b in rng), min(b.l for b in rng), rng


# ---------------------------------------------------------------- numbers

def _q(x, tick):
    return round(x / tick, 6)


def round_down_tick(x, tick=0.05):
    return round(math.floor(_q(x, tick)) * tick, 2)


def round_up_tick(x, tick=0.05):
    return round(math.ceil(_q(x, tick)) * tick, 2)


def round_half_tick(x, tick=0.05):
    return round(math.floor(_q(x, tick) + 0.5) * tick, 2)


def inr(x, decimals=2):
    """Indian grouping: 1234567.8 -> '₹12,34,567.80'."""
    neg = x < 0
    s = ("%.*f" % (decimals, abs(x)))
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return ("-" if neg else "") + "₹" + whole + ("." + frac if frac else "")


def intraday_costs(qty, buy_price, sell_price, cfg):
    """Estimated charges for one intraday round trip (buy then sell) of `qty` shares."""
    c = cfg["costs"]
    buy_val, sell_val = qty * buy_price, qty * sell_price
    turnover = buy_val + sell_val
    brokerage = (min(c["brokerage_cap_inr"], buy_val * c["brokerage_pct"] / 100.0) +
                 min(c["brokerage_cap_inr"], sell_val * c["brokerage_pct"] / 100.0))
    stt = sell_val * c["stt_sell_pct"] / 100.0
    txn = turnover * c["exchange_txn_pct"] / 100.0
    sebi = turnover * c["sebi_per_crore_inr"] / 1e7
    stamp = buy_val * c["stamp_buy_pct"] / 100.0
    gst = (brokerage + txn + sebi) * c["gst_pct"] / 100.0
    total = brokerage + stt + txn + sebi + stamp + gst
    return {"brokerage": round(brokerage, 2), "stt": round(stt, 2), "exchange_txn": round(txn, 2),
            "sebi": round(sebi, 2), "stamp": round(stamp, 2), "gst": round(gst, 2),
            "total": round(total, 2)}


SAFETY = ("Education and tooling, not financial advice. Nothing here places an order: "
          "you place it yourself, after nse-risk passes and you say yes.")
