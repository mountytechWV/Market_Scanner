#!/usr/bin/env python3
"""
Swing Scout (formerly MT Setup Scanner)
================
Nightly scan of liquid US stocks ($1B+ market cap). Each scan becomes a column
on the page, and every stock is tagged with every other scan it passes.

Scans (columns + badges)
  KQ   Qullamaggie flag: 30%+ run, tight base near highs riding the 10/20 EMAs
  MM   Minervini Trend Template
  ON   O'Neil (CAN SLIM style): near highs, RS 80+, EPS growth 25%+, sales growth 20%+
  DB   Darvas box breakout (or sitting just under the box top)
  PEG  Power Earnings Gap: 10%+ gap on 3x volume that is still holding
  SB4  Stockbee 4% daily gainer: up 4%+ on higher volume than yesterday
  SBW  Stockbee 20% weekly gainer: up 20%+ over 5 days
  SB9  Stockbee 9M mover: 9M+ shares traded on an up day
  97C  97 Club: top 3% of the universe on day, week and month returns
  TML  Liquid growth: $100M+/day traded, sales growth 25%+, RS 70+
  52W  New 52-week high within the last 5 sessions
  HV   Highest volume in 1, 3 or 5 years (HV1 / HV3 / HV5)

Extra tags: Weinstein stage (1, 2A, 2B, 2C, 3, 4), ER-n (earnings in n days),
sector ETF with its daily change, RS rank (square) and Setup score (circle).

Data: Nasdaq Trader symbol lists + Yahoo Finance via yfinance. No API keys.

Usage:
  python scanner/scan.py               full scan
  python scanner/scan.py --limit 300   quick test on the first 300 symbols
  python scanner/scan.py --demo        write synthetic demo data (no network)
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

# --------------------------------------------------------------------------
# Settings. Tweak these to loosen or tighten the scans.
# --------------------------------------------------------------------------
CFG = {
    # Universe
    "min_price": 5.0,
    "min_dollar_vol": 10e6,       # 20-day average dollar volume
    "min_mcap": 1e9,              # market cap floor (applied after the profile lookup)
    "min_bars": 130,
    "history_days": 420,
    "per_scan_max": 60,           # max stocks per column
    "history_keep": 120,          # daily files kept in data/history

    # KQ
    "kq_min_adr": 5.0, "kq_min_move": 0.30, "kq_move_lookback": 63,
    "kq_base_min": 3, "kq_base_max": 40, "kq_max_depth": 0.25,
    "kq_max_from_pivot": 0.10, "kq_min_mom_pct": 90,

    # MM (Minervini Trend Template)
    "mm_above_low": 0.30, "mm_from_high": 0.25, "mm_min_rs": 70,

    # ON (O'Neil)
    "on_from_high": 0.15, "on_min_rs": 80, "on_eps_growth": 0.25, "on_sales_growth": 0.20,

    # TML (liquid growth)
    "tml_dollar_vol": 100e6, "tml_sales_growth": 0.25, "tml_min_rs": 70,

    # DB (Darvas)
    "db_confirm": 3, "db_scan_bars": 120, "db_recent": 3, "db_vol_mult": 1.5,
    "db_near_52wh": 0.10, "db_max_height": 0.25, "db_near_top": 0.03,

    # PEG
    "peg_lookback": 15, "peg_min_gap": 0.10, "peg_vol_mult": 3.0, "peg_min_close_pos": 0.5,

    # Stockbee
    "sb4_min_gain": 0.04, "sb4_min_vol": 100_000,
    "sbw_min_gain": 0.20,
    "sb9_min_vol": 9_000_000,

    # Oliver Kell (Cycle of Price Action). Volume = relative to the prior 20 days.
    "kell_rv_min": 2.0,           # Bull Snort / Wedge Pop minimum relative volume
    "kell_rv_strong": 3.0,        # "strong" volume tier
    "kell_snort_min_gain": 0.03,  # Bull Snort: up at least 3% (or 1 ADR, whichever is larger)
    "kell_re_stretch_adr": 2.5,   # Reversal Extension: close at the low was 2.5+ ADRs below the 10 EMA
    "kell_wp_below_bars": 6,      # Wedge Pop: at least 6 of the prior 10 closes were below the 20 EMA
    "kell_bb_base_bars": 25,      # Base n' Break: longest base looked at
    "kell_bb_min_bars": 10,       # Base n' Break: base must be at least 10 days old (from its high)
    "kell_bb_max_depth": 0.15,    # Base n' Break: 15% deep at most, and the range must be tightening
    "kell_bb_rv": 1.5,
    "kell_ext_adr": 3.0,          # Extended: close 3+ ADRs above the 10 EMA
    "kell_exh_adr": 4.5,
    # Minimum price per trader's lists (everything else uses min_price). Sources: O'Neil buys $15+ Nasdaq /
    # $20+ NYSE stocks; Minervini never buys under $12; Kell trades $50+ leaders. Qullamaggie and Stockbee
    # scan down to $1-3, so their lists keep the global $5 floor.
    "min_price_by_scan": {"MM": 12, "VCP": 12, "PP": 12, "ON": 15, "CWH": 15, "FB": 15, "PEG": 15},
    # Stan Weinstein (Stage Analysis): 30-week MA = 150 trading days
    "w_base_days": 60,            # the base (Stage 1 bottom or Stage 3 top) looked back ~12 weeks
    "w_base_max_depth": 0.35,     # a base deeper than 35% is not an orderly Stage 1/3 range
    "w_ma_flat": 0.06,            # 30-week MA moved less than 6% across the base = flat
    "w_near_ma": 0.10,            # most closes in the base within 10% of the MA (price crisscrossing it)
    "w_near_ma_share": 0.6,
    "w_bo_vol": 2.0,              # Stage 2 breakout volume: at least 2x the 50-day average
    "w_recent": 5,                # breakout/breakdown within the last 5 sessions
    "w_setup_gap": 0.03,          # outlined: within 3% of the breakout/breakdown level
    # Morales & Kacher
    "ppv_lookback": 10,           # pocket pivot volume must beat every down-day volume of the prior 10 days
    "ppv_max_ext": 0.05,          # not extended: close no more than 5% above the 10-day line
    "ppv_ma_touch": 0.02,         # the day's low within 2% of the 10-day (or 50-day) line
    "ppv_min_rs": 70,
    "bgu_atr_mult": 0.75,         # buyable gap-up: gap of at least 0.75 x the 40-day ATR
    "bgu_vol": 1.5,               # on at least 1.5x the 50-day average volume
    "bgu_recent": 5,              # still buyable for up to 5 days if it holds the gap day's low
    "kell_min_price": 50,         # all Kell lists: he trades higher-priced leaders, never under $50
    "kell_min_dvol": 50e6,        # all Kell lists: $50M+ average daily dollar volume
    "kell_min_rs": 85,            # Kell buy setups + Bull Snort: leaders only
    "kell_focus_n": 12,           # Kell Focus list size
    "kell_focus_er_days": 5,
    "kell_focus_min_score": 60,   # Kell Focus: setup score must be 60+ too
    "kell_ec_max_drop_adr": 1.5,  # EMA Crossback: the pullback must be orderly (5-day drop no more than 1.5 ADRs)      # earnings this close pushes a stock down the Focus list          # Exhaustion Extension: 4.5+ ADRs above the 10 EMA after a big run, on volume or a gap

    # Qullamaggie: Episodic Pivot + Parabolic Short
    "ep_lookback": 5, "ep_min_gap": 0.10, "ep_vol_mult": 3.0,
    "ps_min_run": 0.50,           # up 50%+ off the 20-day low
    "ps_min_ext": 0.20,           # peak 20%+ above the 10 EMA
    "ps_min_up_days": 3,          # 3+ consecutive up closes

    # Minervini: VCP + Power Play
    "vcp_min_bars": 15, "vcp_max_bars": 65, "vcp_last_max": 0.12, "vcp_first_max": 0.40,
    "vcp_dryup": 0.8,             # last 5 days' volume under 80% of the 50-day average
    "pp_min_move": 1.0, "pp_move_bars": 40, "pp_max_depth": 0.25, "pp_max_flag": 30,

    # O'Neil: Cup with Handle, Flat Base, Follow-Through Day
    "cwh_min_depth": 0.12, "cwh_max_depth": 0.40, "cwh_handle_max": 0.15,
    "fb_min_bars": 25, "fb_max_range": 0.15, "fb_prior_adv": 0.20,
    "oneil_bo_vol": 1.4,          # breakout volume 40%+ above the 50-day average
    "ftd_correction": 0.08,       # index must fall 8%+ for a rally attempt to count
    "ftd_min_gain": 0.0125,       # follow-through day: up 1.25%+ on higher volume, day 4 or later
    "dist_min_drop": 0.002,       # distribution day: down 0.2%+ on higher volume

    # Relative strength
    "rsup_min_gain": 15,          # Rising RS: RS rank up 15+ points in 4 weeks...
    "rsup_min_rs": 70,            # ...and now at least 70
    "rsnh_lead_gap": 0.03,        # RS line at a new high while price is 3%+ below its own high = "leading"
    "dds_market_drop": 0.005,     # a market down day = SPY down 0.5%+
    "dds_min_days": 3,            # need at least 3 market down days in the last 25 sessions
    "dds_max_capture": 25,        # stock captured 25% or less of SPY's drop on those days (negative = it rose)

    # Others
    "c97_pct": 97,                # top 3% on BOTH 1-week and 1-month return
    "profile_budget": 800,        # max extra company profiles fetched per run (fills the group data over a few nights)
    "profile_max_age_days": 45,   # refresh cached sector/industry/shares after this many days
    "leader_min_rs": 80,          # Groups tab: stocks listed as leaders need RS 80+ and Stage 2
    "group_min_size": 2,          # industries need at least this many liquid stocks to be ranked
    "w52_days": 5,
    "er_max_days": 14,
}

SCANS = [
    ("RSNH", "RS Line New High"), ("RSUP", "Rising RS"), ("DDS", "Strong on Down Days"),
    ("EP", "Episodic Pivot"), ("PSHORT", "Parabolic Short"),
    ("VCP", "VCP"), ("PP", "Power Play"),
    ("CWH", "Cup with Handle"), ("FB", "Flat Base"),
    ("KFOCUS", "Kell Focus 12"), ("KELL", "Kell Buy Setups"), ("KRE", "Kell Reversal Extension"), ("KWARN", "Kell Warnings"),
    ("SNORT", "Bull Snort"),
    ("KQ", "Qullamaggie"), ("MM", "Minervini Trend Template"), ("ON", "O'Neil"),
    ("PPV", "Pocket Pivot"), ("BGU", "Buyable Gap-Up"),
    ("W2B", "Stage 2 Breakout"), ("W4B", "Stage 4 Breakdown"),
    ("PEG", "Power Earnings Gap"), ("SB4", "SB 4% Daily"),
    ("SBW", "SB 20% Weekly"), ("SB9", "SB 9M Movers"), ("97C", "97 Club"),
    ("TML", "Liquid Growth"), ("52W", "52-Week Highs"), ("HV", "Highest Volume"),
]

SECTOR_ETF = {
    "Technology": "XLK", "Healthcare": "XLV", "Financial Services": "XLF",
    "Consumer Cyclical": "XLY", "Consumer Defensive": "XLP", "Industrials": "XLI",
    "Energy": "XLE", "Utilities": "XLU", "Real Estate": "XLRE",
    "Basic Materials": "XLB", "Communication Services": "XLC",
}

INDEX_ETF = {"S&P 500": "SPY", "Nasdaq 100": "QQQ", "Russell 2000": "IWM", "Dow 30": "DIA"}
ALL_ETFS = list(SECTOR_ETF.values()) + list(INDEX_ETF.values())

BAD_NAME = re.compile(
    r"warrant|\bright(s)?\b|\bunits?\b|preferred|\bnotes?\b|debenture|\d+(\.\d+)?\s*%", re.I)


# --------------------------------------------------------------------------
# Data access (Yahoo / Nasdaq). Swap these out to change data providers.
# --------------------------------------------------------------------------
EXCHANGES: dict[str, str] = {}   # ticker -> TradingView exchange prefix, filled by load_universe
TV_EXCH = {"N": "NYSE", "A": "AMEX", "P": "AMEX", "Z": "CBOE", "V": "NYSE"}


def load_universe() -> dict[str, str]:
    import requests

    sources = [
        ("https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt", "Symbol"),
        ("https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt", "ACT Symbol"),
    ]
    names: dict[str, str] = {}
    for url, col in sources:
        txt = requests.get(url, timeout=30, headers={"User-Agent": "mt-setup-scanner"}).text
        df = pd.read_csv(io.StringIO(txt), sep="|", dtype=str)
        df = df[df[col].notna() & ~df[col].str.startswith("File Creation")]
        if "Test Issue" in df:
            df = df[df["Test Issue"] == "N"]
        if "ETF" in df:
            df = df[df["ETF"] == "N"]
        exch = dict(zip(df[col], df["Exchange"])) if "Exchange" in df else {}
        for sym, name in zip(df[col], df["Security Name"].fillna("")):
            if any(ch in sym for ch in "$^~ =") or BAD_NAME.search(name):
                continue
            key = sym.replace(".", "-")
            names[key] = name.split(" - ")[0].strip()
            EXCHANGES[key] = "NASDAQ" if col == "Symbol" else TV_EXCH.get(exch.get(sym, ""), "NYSE")
    return names


def download_bars(tickers: list[str], start: str, chunk: int = 200) -> dict[str, pd.DataFrame]:
    import yfinance as yf

    out: dict[str, pd.DataFrame] = {}
    for k in range(0, len(tickers), chunk):
        batch = tickers[k : k + chunk]
        df = None
        for attempt in range(3):
            try:
                df = yf.download(batch, start=start, interval="1d", auto_adjust=False,  # split-adjusted only, like Schwab and most charts
                                 actions=False, group_by="ticker", threads=True, progress=False)
                break
            except Exception as e:
                print(f"  batch {k}: attempt {attempt + 1} failed: {e}", file=sys.stderr)
                time.sleep(5 * (attempt + 1))
        if df is None or df.empty:
            continue
        for t in batch:
            try:
                sub = df[t] if isinstance(df.columns, pd.MultiIndex) else df
            except KeyError:
                continue
            sub = sub[["Open", "High", "Low", "Close", "Volume"]].dropna()
            sub = sub[(sub["High"] > 0) & (sub["Low"] > 0)]
            if len(sub):
                out[t] = sub
        if len(tickers) > chunk:
            print(f"  downloaded {min(k + chunk, len(tickers))}/{len(tickers)}")
        time.sleep(1)
    return out


def fetch_info(tickers: list[str]) -> dict[str, dict]:
    """Profile + fundamentals + next earnings date, one Yahoo call per ticker."""
    import yfinance as yf

    def one(t):
        for attempt in range(2):
            try:
                i = yf.Ticker(t).info or {}
                ts = [i.get("earningsTimestampStart"), i.get("earningsTimestamp")]
                return t, {
                    "marketCap": i.get("marketCap"), "sector": i.get("sector"),
                    "industry": i.get("industry"), "name": i.get("shortName"),
                    "epsGrowth": i.get("earningsQuarterlyGrowth"),
                    "salesGrowth": i.get("revenueGrowth"),
                    "earningsTs": [x for x in ts if x],
                    "shares": i.get("sharesOutstanding"),
                    "shortFloat": i.get("shortPercentOfFloat"), "shortRatio": i.get("shortRatio"),
                }
            except Exception:
                time.sleep(2)
        return t, {}

    with ThreadPoolExecutor(8) as ex:
        return dict(ex.map(one, tickers))


# --------------------------------------------------------------------------
# Schwab provider (runs on your PC; keys come from Windows Credential Manager)
# --------------------------------------------------------------------------
class RateLimiter:
    def __init__(self, per_min: float):
        import threading
        self.interval, self.lock, self.next = 60.0 / per_min, threading.Lock(), time.monotonic()

    def wait(self):
        with self.lock:
            now = time.monotonic()
            t = max(now, self.next)
            self.next = t + self.interval
        time.sleep(max(0.0, t - now))


class SchwabLoginExpired(RuntimeError):
    pass


def _schwab_syms(t: str) -> list[str]:
    return list(dict.fromkeys([t.replace("-", "."), t.replace("-", "/")]))


def schwab_prefilter(client, tickers: list[str], cfg=CFG, limiter=None) -> list[str]:
    """One quote call per 200 symbols to drop illiquid names before pulling bars."""
    from schwab.client import Client

    limiter = limiter or RateLimiter(110)
    fields = [Client.Quote.Fields.QUOTE, Client.Quote.Fields.FUNDAMENTAL]
    keep = []
    for k in range(0, len(tickers), 200):
        batch = tickers[k : k + 200]
        sym_map = {t.replace("-", "."): t for t in batch}
        limiter.wait()
        r = client.get_quotes(list(sym_map), fields=fields)
        if r.status_code == 401:
            raise SchwabLoginExpired("Schwab login expired")
        if r.status_code != 200:
            keep.extend(batch)                      # can't prefilter this batch; keep it
            continue
        data = r.json()
        for s, t in sym_map.items():
            q = data.get(s) or {}
            quote, fund = q.get("quote") or {}, q.get("fundamental") or {}
            px = quote.get("lastPrice") or quote.get("closePrice") or 0
            vol = fund.get("avg10DaysVolume") or quote.get("totalVolume") or 0
            if px >= cfg["min_price"] and px * vol >= cfg["min_dollar_vol"] * 0.7:
                keep.append(t)
    return keep


def schwab_bars(client, tickers: list[str], start: str, per_min: int = 110, workers: int = 4,
                limiter=None) -> dict[str, pd.DataFrame]:
    limiter = limiter or RateLimiter(per_min)
    start_dt = dt.datetime.fromisoformat(start)

    def to_frame(candles):
        df = pd.DataFrame(candles)
        idx = (pd.to_datetime(df["datetime"], unit="ms", utc=True)
               .dt.tz_convert("America/New_York").dt.normalize().dt.tz_localize(None))
        out = pd.DataFrame({"Open": df["open"].values, "High": df["high"].values, "Low": df["low"].values,
                            "Close": df["close"].values, "Volume": df["volume"].values}, index=idx.values)
        out = out[~out.index.duplicated(keep="last")].sort_index()
        return out[(out["High"] > 0) & (out["Low"] > 0)]

    def one(t):
        for sym in _schwab_syms(t):
            for attempt in range(3):
                limiter.wait()
                try:
                    r = client.get_price_history_every_day(sym, start_datetime=start_dt,
                                                           need_extended_hours_data=False)
                except Exception:
                    time.sleep(2)
                    continue
                if r.status_code == 401:
                    raise SchwabLoginExpired("Schwab login expired")
                if r.status_code == 429:
                    time.sleep(10)
                    continue
                if r.status_code != 200:
                    break
                candles = r.json().get("candles") or []
                if candles:
                    return t, to_frame(candles)
                break
        return t, None

    out = {}
    with ThreadPoolExecutor(workers) as ex:
        for i, (t, df) in enumerate(ex.map(one, tickers), 1):
            if df is not None and len(df):
                out[t] = df
            if i % 250 == 0 or i == len(tickers):
                print(f"  schwab bars {i}/{len(tickers)}", flush=True)
    return out


def verify_earnings(stocks: list[dict]) -> None:
    """Mark PEG / EP gaps as earnings (True), non-earnings (False) or unknown (None)."""
    import yfinance as yf

    def check(s):
        try:
            ed = yf.Ticker(s["ticker"]).get_earnings_dates(limit=16)
            if ed is None or ed.empty:
                return
            days = [pd.Timestamp(x).date() for x in ed.index]
            for code in ("PEG", "EP"):
                b = s["badges"].get(code)
                if b:
                    gap_day = pd.Timestamp(b["date"]).date()
                    b["earnings"] = any(0 <= (gap_day - d).days <= 4 for d in days)
        except Exception:
            pass

    with ThreadPoolExecutor(6) as ex:
        list(ex.map(check, [s for s in stocks if "PEG" in s["badges"] or "EP" in s["badges"]]))


def extend_hv(stocks: list[dict], start5y: str, bars_fn=None) -> None:
    """HV1 stocks: check whether today's volume is also a 3- or 5-year high."""
    todo = [s for s in stocks if "HV" in s["badges"]]
    if not todo:
        return
    bars = (bars_fn or download_bars)([s["ticker"] for s in todo], start5y)
    for s in todo:
        df = bars.get(s["ticker"])
        if df is None or len(df) < 300:
            continue
        v = df["Volume"].to_numpy(float)
        yrs = 1
        for y in (3, 5):
            if len(v) >= 252 * y * 0.95 and v[-1] >= v[-252 * y:].max():
                yrs = y
        s["badges"]["HV"]["years"] = yrs


# --------------------------------------------------------------------------
# Indicators
# --------------------------------------------------------------------------
def ema(x, n):
    return pd.Series(x).ewm(span=n, adjust=False).mean().to_numpy()


def sma(x, n):
    return pd.Series(x).rolling(n).mean().to_numpy()


def atr(h, l, c, n):
    prev = np.concatenate([[c[0]], c[:-1]])
    tr = np.maximum(h - l, np.maximum(abs(h - prev), abs(l - prev)))
    return float(tr[-n:].mean())


def ret(c, k):
    k = min(k, len(c) - 1)
    return float(c[-1] / c[-1 - k] - 1)


def pct_rank(values: pd.Series) -> pd.Series:
    return (values.rank(pct=True) * 98 + 1).round().clip(1, 99)


def weinstein_stage(c) -> dict | None:
    """Weinstein stage vs. the 30-week (150-day) MA, with sub-letters:
    1A basing below the MA, 1B basing above it (getting ready); 2A early, 2B mature,
    2C extended advance; 3A topping above the MA, 3B topping below it; 4A early, 4B late decline."""
    s = sma(c, 150)
    if len(c) < 175 or np.isnan(s[-21]):
        return None
    slope = s[-1] / s[-21] - 1
    ext = c[-1] / s[-1] - 1
    above, rising = c[-1] > s[-1], slope > 0
    older = s[-61] if not np.isnan(s[-61]) else s[-21]
    if above and rising:
        below = np.where(c < s)[0]
        age = int(len(c) - 1 - below[-1]) if len(below) else len(c)
        st = "2C" if ext >= 0.50 else ("2A" if age <= 60 and ext < 0.30 else "2B")
    elif not above and not rising:
        up = np.where(c > s)[0]
        age = int(len(c) - 1 - up[-1]) if len(up) else len(c)
        st = "4A" if age <= 60 else "4B"
    elif above:                      # above a flat/falling MA
        st = "1B" if s[-1] < older else "3A"
        age = None
    else:                            # below a still-rising MA
        st = "3B" if s[-1] >= older else "1A"
        age = None
    return {"stage": st, "ext": round(ext * 100, 1), "age": age}


# --------------------------------------------------------------------------
# Setup detectors (unchanged from v1)
# --------------------------------------------------------------------------
def detect_kq(o, h, l, c, v, adr, cfg=CFG):
    n = len(c)
    if adr < cfg["kq_min_adr"] or n < cfg["kq_base_max"] + cfg["kq_move_lookback"] + 2:
        return None
    w0, w1 = n - 1 - cfg["kq_base_max"], n - 1
    ph = w0 + int(np.argmax(h[w0:w1]))
    base_len = (n - 1) - ph
    if base_len < cfg["kq_base_min"]:
        return None
    pivot = float(h[ph])
    pre_low = float(l[max(0, ph - cfg["kq_move_lookback"]) : ph + 1].min())
    move = pivot / pre_low - 1
    if move < cfg["kq_min_move"]:
        return None
    depth = 1 - float(l[ph + 1 :].min()) / pivot
    if depth > cfg["kq_max_depth"]:
        return None
    e10, e20, s50 = ema(c, 10), ema(c, 20), sma(c, 50)
    if not (c[-1] > e20[-1] and e10[-1] >= e20[-1] and c[-1] > s50[-1]):
        return None
    dist = c[-1] / pivot - 1
    if c[-1] > pivot:
        state = "breakout"
    elif dist >= -min(cfg["kq_max_from_pivot"], 2.5 * adr / 100):
        state = "setup"
    else:
        return None
    half = ph + 1 + max(1, (n - ph - 1) // 2)
    higher_lows = bool(l[half:].min() >= l[ph + 1 : half].min()) if half < n else None
    return {"state": state, "pivot": round(pivot, 2), "priorMove": round(move * 100, 1),
            "baseBars": int(base_len), "baseDepth": round(depth * 100, 1),
            "distPct": round(dist * 100, 2), "higherLows": higher_lows,
            "volRatio": round(float(v[-1] / v[-51:-1].mean()), 2)}


def detect_db(h, l, c, v, cfg=CFG):
    n, k = len(c), cfg["db_confirm"]
    i0 = max(1, n - cfg["db_scan_bars"])
    state, top, top_i, bot, bot_i = "seek_top", h[i0], i0, None, None
    last_break = None
    for i in range(i0 + 1, n):
        if state == "seek_top":
            if h[i] > top:
                top, top_i = h[i], i
            elif i - top_i >= k:
                seg = l[top_i + 1 : i + 1]
                bot_i = top_i + 1 + int(np.argmin(seg))
                bot = l[bot_i]
                state = "box" if i - bot_i >= k else "seek_bot"
        elif state == "seek_bot":
            if h[i] > top:
                state, top, top_i = "seek_top", h[i], i
            elif l[i] < bot:
                bot, bot_i = l[i], i
            elif i - bot_i >= k:
                state = "box"
        elif state == "box":
            if c[i] > top:
                last_break = (i, float(top), float(bot))
                state, top, top_i = "seek_top", h[i], i
            elif c[i] < bot:
                state, top, top_i = "seek_top", h[i], i
    hi52 = float(h[-252:].max())

    def box_ok(t, b):
        return t >= hi52 * (1 - cfg["db_near_52wh"]) and (t - b) / t <= cfg["db_max_height"]

    if last_break:
        i, t, b = last_break
        avg = v[max(0, i - 50) : i].mean()
        vr = float(v[i] / avg) if avg > 0 else 0
        if (n - 1 - i) < cfg["db_recent"] and c[-1] > t and vr >= cfg["db_vol_mult"] and box_ok(t, b):
            return {"state": "breakout", "boxTop": round(t, 2), "boxBottom": round(b, 2),
                    "boxHeight": round((t - b) / t * 100, 1), "daysAgo": int(n - 1 - i),
                    "breakoutVol": round(vr, 2), "distPct": round((c[-1] / t - 1) * 100, 2)}
    if state == "box" and box_ok(float(top), float(bot)) and c[-1] >= top * (1 - cfg["db_near_top"]):
        return {"state": "setup", "boxTop": round(float(top), 2), "boxBottom": round(float(bot), 2),
                "boxHeight": round((top - bot) / top * 100, 1),
                "distPct": round((c[-1] / top - 1) * 100, 2)}
    return None


def detect_peg(o, h, l, c, v, cfg=CFG):
    n = len(c)
    for i in range(n - 1, max(51, n - 1 - cfg["peg_lookback"]), -1):
        gap = o[i] / c[i - 1] - 1
        if gap < cfg["peg_min_gap"]:
            continue
        avg = v[i - 50 : i].mean()
        if avg <= 0 or v[i] < cfg["peg_vol_mult"] * avg:
            continue
        rng = h[i] - l[i]
        if rng <= 0 or (c[i] - l[i]) / rng < cfg["peg_min_close_pos"]:
            continue
        if c[-1] < l[i]:
            return None
        return {"state": "breakout" if i == n - 1 else "holding", "idx": int(i),
                "gapPct": round(gap * 100, 1), "volRatio": round(float(v[i] / avg), 1),
                "gapLow": round(float(l[i]), 2), "gapHigh": round(float(h[i]), 2),
                "daysAgo": int(n - 1 - i), "distPct": round((c[-1] / h[i] - 1) * 100, 2),
                "earnings": None}
    return None


def detect_kell(o, h, l, c, v, adr, cfg=CFG) -> dict:
    """Oliver Kell's Cycle of Price Action, read on the daily chart:
    Reversal Extension -> Wedge Pop -> EMA Crossback -> Base n' Break -> Exhaustion Extension -> Wedge Drop.
    Extension is measured from the 10 EMA; relative volume uses a 20-day baseline."""
    n = len(c)
    out = {}
    if n < 70:
        return out
    e10, e20, s50 = ema(c, 10), ema(c, 20), sma(c, 50)
    base_vol = v[-21:-1].mean()
    rv = float(v[-1] / base_vol) if base_vol > 0 else 0.0
    rng = h[-1] - l[-1]
    cpos = (c[-1] - l[-1]) / rng if rng > 0 else 0.5
    a = adr / 100
    g = c[-1] / c[-2] - 1
    ext10 = c[-1] / e10[-1] - 1
    ext_adr = ext10 / a if a > 0 else 0
    rv_r = round(rv, 1)

    # Bull Snort: big up day on 2X+ relative volume, closing near the high
    if rv >= cfg["kell_rv_min"] and g >= max(a, cfg["kell_snort_min_gain"]) and cpos >= 0.7:
        out["SNORT"] = {"state": "breakout" if rv >= cfg["kell_rv_strong"] else "hit",
                        "rv": rv_r, "chg": round(g * 100, 1)}

    # Reversal Extension: stretched far below the 10 EMA at a fresh low, then a reversal day
    lo_i = n - 3 + int(np.argmin(l[-3:]))
    stretch = (1 - c[lo_i] / e10[lo_i]) / a if a > 0 else 0
    if (l[lo_i] <= l[-50:].min() * 1.0001 and stretch >= cfg["kell_re_stretch_adr"]
            and e20[-1] < e20[-6] and c[-1] > h[-2] and g > 0 and cpos >= 0.6 and c[-1] < e20[-1]):
        out["KRE"] = {"state": "hit", "stretchAdr": round(float(stretch), 1), "low": round(float(l[lo_i]), 2), "rv": rv_r}

    # Buy setups (one phase per stock: Wedge Pop > Base n' Break > EMA Crossback)
    below = int((c[-11:-1] < e20[-11:-1]).sum())
    if (c[-1] > e10[-1] and c[-1] > e20[-1] and below >= cfg["kell_wp_below_bars"]
            and rv >= cfg["kell_rv_min"] and cpos >= 0.5 and c[-1] > h[-6:-1].max()):
        tight = bool((h[-6:-1].max() - l[-6:-1].min()) < (h[-16:-6].max() - l[-16:-6].min()))
        out["KELL"] = {"state": "breakout", "phase": "WP", "rv": rv_r, "barsBelow": below, "tight": tight,
                       "trigger": round(float(h[-6:-1].max()), 2)}
    uptrend = e10[-1] > e20[-1] > s50[-1] and s50[-1] > s50[-11]
    if "KELL" not in out and uptrend:
        w = cfg["kell_bb_base_bars"]
        bh_i = n - 1 - w + int(np.argmax(h[-w - 1:-1]))
        bh = float(h[bh_i])
        blen = n - 1 - bh_i                          # days in the base, counted from its high
        bl = float(l[bh_i:n - 1].min())
        depth = 1 - bl / bh
        half = max(blen // 2, 3)
        recent_rng = (h[-6:-1].max() - l[-6:-1].min()) / bh
        early_rng = (h[bh_i:bh_i + half].max() - l[bh_i:bh_i + half].min()) / bh
        tightening = bool(recent_rng < early_rng * 0.8)
        if blen >= cfg["kell_bb_min_bars"] and depth <= cfg["kell_bb_max_depth"] and tightening:
            info = {"phase": "BB", "baseHigh": round(bh, 2), "baseDepth": round(depth * 100, 1),
                    "baseDays": int(blen), "trigger": round(bh, 2)}
            if c[-1] > bh and rv >= cfg["kell_bb_rv"]:
                out["KELL"] = {"state": "breakout", **info, "rv": rv_r}
            elif bh * 0.97 <= c[-1] <= bh:
                out["KELL"] = {"state": "setup", **info, "distPct": round((c[-1] / bh - 1) * 100, 2)}
    if "KELL" not in out and uptrend and e20[-1] > e20[-6] and c[-1] > s50[-1]:
        touched = any(l[k] <= e10[k] * 1.005 for k in range(n - 3, n))
        prior_run = float(np.max(c[-20:-3] / e10[-20:-3] - 1)) >= 2 * a
        light = v[-3:].mean() < base_vol
        orderly = (c[-1] / c[-6] - 1) >= -cfg["kell_ec_max_drop_adr"] * a
        if touched and c[-1] >= e20[-1] and prior_run and light and orderly:
            out["KELL"] = {"state": "setup", "phase": "EC", "ema10": round(float(e10[-1]), 2),
                           "ema20": round(float(e20[-1]), 2), "trigger": round(float(e10[-1]), 2), "pullbackVol": round(float(v[-3:].mean() / base_vol), 2)}

    # Warnings: Exhaustion Extension > Extended > Wedge Drop
    run = c[-1] / c[-21] - 1
    gap = o[-1] / c[-2] - 1
    if e20[-1] > e20[-6] and ext_adr >= cfg["kell_exh_adr"] and run >= 0.25 and (rv >= cfg["kell_rv_min"] or gap >= a):
        out["KWARN"] = {"state": "hit", "phase": "EXH", "extAdr": round(float(ext_adr), 1), "run": round(run * 100, 1), "rv": rv_r}
    elif e20[-1] > e20[-6] and ext_adr >= cfg["kell_ext_adr"]:
        out["KWARN"] = {"state": "hit", "phase": "EXT", "extAdr": round(float(ext_adr), 1), "ext10": round(ext10 * 100, 1)}
    elif (c[-1] < e10[-1] and c[-1] < e20[-1] and c[-2] >= e20[-2]
          and int((c[-11:-1] > e20[-11:-1]).sum()) >= 8 and e20[-1] > e20[-11]):
        out["KWARN"] = {"state": "hit", "phase": "WD", "rv": rv_r}
    return out


def _rv50(v, i=-1):
    n = len(v)
    i = i % n
    avg = v[max(0, i - 50):i].mean()
    return float(v[i] / avg) if avg > 0 else 0.0


def detect_ep(o, h, l, c, v, cfg=CFG):
    """Qullamaggie Episodic Pivot: 10%+ gap on 3x+ volume (earnings or news) in the last few days, still holding."""
    n = len(c)
    for i in range(n - 1, max(51, n - 1 - cfg["ep_lookback"]), -1):
        gap = o[i] / c[i - 1] - 1
        if gap < cfg["ep_min_gap"]:
            continue
        rv = _rv50(v, i)
        if rv < cfg["ep_vol_mult"]:
            continue
        if c[-1] < l[i]:
            return None
        prior = c[i - 1] / c[max(0, i - 64)] - 1
        return {"state": "breakout" if i == n - 1 else "holding", "idx": int(i), "gapPct": round(gap * 100, 1),
                "rv": round(rv, 1), "gapLow": round(float(l[i]), 2), "gapHigh": round(float(h[i]), 2),
                "daysAgo": int(n - 1 - i), "priorMove": round(prior * 100, 1), "neglected": bool(prior < 0.20),
                "earnings": None}
    return None


def detect_pshort(o, h, l, c, v, adr, cfg=CFG):
    """Qullamaggie Parabolic Short: huge run in days/weeks, 3+ straight up days, far above the 10 EMA.
    'setup' = still running (watch); 'breakout' (filled) = first red day after the run (the crack)."""
    n = len(c)
    if n < 30 or adr <= 0:
        return None
    k, ups = n - 2, 0
    while k > 0 and c[k] > c[k - 1]:
        ups += 1
        k -= 1
    peak, run_low = float(h[-3:].max()), float(l[-20:].min())
    run = peak / run_low - 1
    e10 = ema(c, 10)
    ext = peak / e10[-1] - 1
    if run < cfg["ps_min_run"] or ext < cfg["ps_min_ext"]:
        return None
    if c[-1] > c[-2] and ups + 1 >= cfg["ps_min_up_days"]:
        state, days = "setup", ups + 1
    elif c[-1] < c[-2] and c[-1] < o[-1] and ups >= cfg["ps_min_up_days"]:
        state, days = "breakout", ups
    else:
        return None
    return {"state": state, "run": round(run * 100, 1), "upDays": int(min(days, 30)), "ext10": round(float(ext) * 100, 1),
            "peak": round(peak, 2)}


def _swing_highs(h, start, end, k=3):
    """Swing highs, with highs within k bars of each other merged (flat tops count once)."""
    raw = [i for i in range(start, end) if h[i] >= h[max(0, i - k):i + k + 1].max()]
    out = []
    for i in raw:
        if out and i - out[-1] <= k:
            if h[i] > h[out[-1]]:
                out[-1] = i
        else:
            out.append(i)
    return out


def _zigzag(h, l, start, end, thr):
    """Alternating swing highs ('H') and lows ('L') that move at least `thr` (fraction) from each other."""
    piv, trend, hi_i, lo_i = [], "up", start, start
    for i in range(start + 1, end):
        if trend == "up":
            if h[i] > h[hi_i]:
                hi_i = i
            elif l[i] < h[hi_i] * (1 - thr):
                piv.append(("H", hi_i))
                trend, lo_i = "down", i
        else:
            if l[i] < l[lo_i]:
                lo_i = i
            elif h[i] > l[lo_i] * (1 + thr):
                piv.append(("L", lo_i))
                trend, hi_i = "up", i
    piv.append(("L", lo_i) if trend == "down" else ("H", hi_i))
    return piv


def detect_vcp(o, h, l, c, v, adr, cfg=CFG):
    """Minervini VCP: in an uptrend, a base whose pullbacks get smaller (e.g. 25% -> 12% -> 6%) with volume drying up.
    Swings are found with a zigzag that ignores moves smaller than ~1 ADR."""
    n = len(c)
    if n < 160:
        return None
    s50, s150 = sma(c, 50), sma(c, 150)
    if not (c[-1] > s50[-1] > s150[-1] and s150[-1] > s150[-21]):
        return None
    start = n - 1 - cfg["vcp_max_bars"]
    bh_i = start + int(np.argmax(h[start:n - 3]))
    if n - 1 - bh_i < cfg["vcp_min_bars"]:
        return None
    thr = max(0.025, 1.0 * adr / 100)
    piv = _zigzag(h, l, bh_i, n - 1, thr)
    legs = [(piv[k][1], piv[k + 1][1]) for k in range(len(piv) - 1) if piv[k][0] == "H" and piv[k + 1][0] == "L"]
    ds = [1 - float(l[b]) / float(h[a]) for a, b in legs]
    if not 2 <= len(ds) <= 6:
        return None
    shrinking = all(b < a * 0.95 for a, b in zip(ds, ds[1:]))
    if not (shrinking and ds[0] <= cfg["vcp_first_max"] and ds[-1] <= cfg["vcp_last_max"] and ds[0] >= 2 * ds[-1]):
        return None
    pivot = float(h[legs[-1][0]:n - 1].max())
    vavg = v[-51:-1].mean()
    dry = bool(v[-6:-1].mean() < cfg["vcp_dryup"] * vavg)
    rv = _rv50(v)
    if c[-1] > pivot and rv >= cfg["oneil_bo_vol"]:
        state = "breakout"
    elif pivot * 0.95 <= c[-1] <= pivot and dry:
        state = "setup"
    else:
        return None
    return {"state": state, "pivot": round(pivot, 2), "contractions": [round(d * 100, 1) for d in ds],
            "dryUp": dry, "rv": round(rv, 1), "baseBars": int(n - 1 - bh_i), "distPct": round((c[-1] / pivot - 1) * 100, 2)}


def detect_pp(o, h, l, c, v, cfg=CFG):
    """Minervini Power Play (high tight flag): ~100%+ in about 8 weeks, then a tight 25%-or-less flag."""
    n = len(c)
    if n < cfg["pp_move_bars"] + cfg["pp_max_flag"] + 5:
        return None
    w0 = n - 1 - cfg["pp_max_flag"]
    ph = w0 + int(np.argmax(h[w0:n - 1]))
    flag = n - 1 - ph
    if flag < 3:
        return None
    pivot = float(h[ph])
    pre_low = float(l[max(0, ph - cfg["pp_move_bars"]):ph + 1].min())
    move = pivot / pre_low - 1
    depth = 1 - float(l[ph + 1:].min()) / pivot
    if move < cfg["pp_min_move"] or depth > cfg["pp_max_depth"]:
        return None
    if c[-1] > pivot:
        state = "breakout"
    elif c[-1] >= pivot * 0.90:
        state = "setup"
    else:
        return None
    return {"state": state, "pivot": round(pivot, 2), "move": round(move * 100, 1), "flagBars": int(flag),
            "depth": round(depth * 100, 1), "distPct": round((c[-1] / pivot - 1) * 100, 2)}


def detect_cwh(o, h, l, c, v, cfg=CFG):
    """O'Neil Cup with Handle: prior 25%+ advance, a 12-40% cup that recovers to near the left lip,
    then a 5-30 day handle that holds in the upper half of the cup and is no deeper than 15%."""
    n = len(c)
    if n < 120:
        return None
    best = None
    for iL in range(max(20, n - 250), n - 35):
        L = h[iL]
        if L < h[max(0, iL - 5):iL + 6].max():
            continue
        seg = l[iL + 1:n - 5]
        if len(seg) < 20:
            continue
        ib = iL + 1 + int(np.argmin(seg))
        bottom = float(l[ib])
        depth = 1 - bottom / L
        if not (cfg["cwh_min_depth"] <= depth <= cfg["cwh_max_depth"]) or ib - iL < 10:
            continue
        iR = ib + int(np.argmax(h[ib:n - 1]))
        R = float(h[iR])
        if not (L * 0.90 <= R <= L * 1.05) or iR - ib < 10:
            continue
        handle = n - 1 - iR
        if not 5 <= handle <= 30:
            continue
        hlow = float(l[iR + 1:].min())
        if 1 - hlow / R > cfg["cwh_handle_max"] or hlow < bottom + 0.5 * (L - bottom):
            continue
        pre = float(l[max(0, iL - 130):iL + 1].min())
        if L / pre - 1 < 0.25:
            continue
        best = {"pivot": R, "depth": depth, "cupBars": iR - iL, "handleBars": handle, "handleDepth": 1 - hlow / R,
                "handleDry": bool(v[iR + 1:n - 1].mean() < v[iL:iR].mean()) if n - 1 > iR + 1 else None}
    if not best:
        return None
    pivot, rv = best["pivot"], _rv50(v)
    if c[-1] > pivot and rv >= cfg["oneil_bo_vol"]:
        state = "breakout"
    elif pivot * 0.95 <= c[-1] <= pivot:
        state = "setup"
    else:
        return None
    return {"state": state, "pivot": round(pivot, 2), "cupDepth": round(best["depth"] * 100, 1),
            "cupWeeks": round(best["cupBars"] / 5), "handleDays": int(best["handleBars"]),
            "handleDepth": round(best["handleDepth"] * 100, 1), "handleDry": best["handleDry"],
            "rv": round(rv, 1), "distPct": round((c[-1] / pivot - 1) * 100, 2)}


def detect_fb(o, h, l, c, v, cfg=CFG):
    """O'Neil Flat Base: 5+ weeks moving sideways within 15%, after a 20%+ advance, above the 50-day."""
    n = len(c)
    if n < 100:
        return None
    hi, lo, length = h[n - 2], l[n - 2], 0
    for k in range(n - 2, max(0, n - 2 - 100), -1):
        hi, lo = max(hi, h[k]), min(lo, l[k])
        if hi / lo - 1 > cfg["fb_max_range"]:
            break
        length += 1
    if length < cfg["fb_min_bars"]:
        return None
    start = n - 1 - length
    adv = c[start] / float(c[max(0, start - 65):start + 1].min()) - 1
    s50 = sma(c, 50)
    if adv < cfg["fb_prior_adv"] or c[-1] < s50[-1]:
        return None
    base_hi = float(h[start:n - 1].max())
    base_lo = float(l[start:n - 1].min())
    rv = _rv50(v)
    if c[-1] > base_hi and rv >= cfg["oneil_bo_vol"]:
        state = "breakout"
    elif base_hi * 0.95 <= c[-1] <= base_hi:
        state = "setup"
    else:
        return None
    return {"state": state, "pivot": round(base_hi, 2), "weeks": round(length / 5, 1),
            "range": round((base_hi / base_lo - 1) * 100, 1), "priorAdv": round(adv * 100, 1), "rv": round(rv, 1),
            "distPct": round((c[-1] / base_hi - 1) * 100, 2)}


def market_pulse(name: str, sym: str, df: pd.DataFrame, cfg=CFG) -> dict | None:
    """O'Neil market direction: rally attempt, Follow-Through Day and distribution-day count (ETF volume as proxy)."""
    if df is None or len(df) < 80:
        return None
    c, h, l, v = (df[k].to_numpy(float) for k in ("Close", "High", "Low", "Volume"))
    dates = [str(pd.Timestamp(x).date()) for x in df.index]
    n = len(c)
    dist = sum(1 for k in range(n - 25, n) if c[k] / c[k - 1] - 1 <= -cfg["dist_min_drop"] and v[k] > v[k - 1])
    i_low = n - 60 + int(np.argmin(l[-60:]))
    peak = float(h[max(0, i_low - 60):i_low + 1].max())
    decline = 1 - l[i_low] / peak
    out = {"name": name, "sym": sym, "distDays": int(dist), "decline": round(decline * 100, 1),
           "lowDate": dates[i_low], "ftdDate": None, "rallyDay": None}
    if decline < cfg["ftd_correction"]:
        out["status"] = "Uptrend"
    else:
        d1 = None
        for k in range(i_low, n):
            rng = h[k] - l[k]
            if c[k] > c[k - 1] or (k == i_low and rng > 0 and (c[k] - l[k]) / rng >= 0.5):
                d1 = k
                break
        if d1 is None:
            out["status"] = "Correction"
        else:
            out["rallyDay"] = int(n - d1)
            ftd = next((k for k in range(d1 + 3, n) if c[k] / c[k - 1] - 1 >= cfg["ftd_min_gain"] and v[k] > v[k - 1]), None)
            if ftd is not None:
                out["status"], out["ftdDate"] = "Confirmed uptrend", dates[ftd]
            else:
                out["status"] = "Rally attempt"
    if out["status"] in ("Uptrend", "Confirmed uptrend") and dist >= 6:
        out["status"] = "Uptrend under pressure"
    return out


# --------------------------------------------------------------------------
# Technical pass (price/volume only)
# --------------------------------------------------------------------------
def _raw_rs(c, k=0):
    c = c[: len(c) - k] if k else c
    return 0.4 * ret(c, 63) + 0.2 * ret(c, 126) + 0.2 * ret(c, 189) + 0.2 * ret(c, 252)


def _mansfield(c, spy):
    """Mansfield relative strength (Weinstein): RS line vs its own 52-week average, in %. >0 = outperforming."""
    if spy is None:
        return None, None
    rl = c / spy
    def at(k):
        w = rl[len(rl) - 252 - k:len(rl) - k] if k else rl[-252:]
        w = w[np.isfinite(w)]
        x = rl[-1 - k]
        return (float(x / w.mean() - 1) * 100) if len(w) > 120 and np.isfinite(x) else None
    return at(0), at(20)


def detect_weinstein(o, h, l, c, v, spy, cfg=CFG):
    """Stan Weinstein: Stage 2 breakout (W2B, long) and Stage 4 breakdown (W4B, short)."""
    n = len(c)
    if n < 230:
        return {}
    s150 = sma(c, 150)
    B, out = cfg["w_base_days"], {}
    mrs, mrs20 = _mansfield(c, spy)

    def base_ok(i):
        """Was there a sideways base (Stage 1 or 3) in the B bars before bar i?"""
        hb, lb, cb, mb = h[i - B:i], l[i - B:i], c[i - B:i], s150[i - B:i]
        if not np.all(np.isfinite(mb)):
            return None
        depth = 1 - lb.min() / hb.max()
        flat = abs(mb[-1] / mb[0] - 1) <= cfg["w_ma_flat"]
        near = float(np.mean(np.abs(cb / mb - 1) <= cfg["w_near_ma"]))
        if depth <= cfg["w_base_max_depth"] and flat and near >= cfg["w_near_ma_share"]:
            return float(hb.max()), float(lb.min()), round(depth * 100, 1)
        return None

    ma_up = s150[-1] >= s150[-6] * 0.998     # flat or turning up
    ma_dn = s150[-1] <= s150[-6] * 1.002     # flat or rolling over
    # ---- Stage 2 breakout (long) ----
    for k in range(1, cfg["w_recent"] + 1):
        i = n - k
        bo = base_ok(i)
        if not bo:
            continue
        top, bot, depth = bo
        av = v[i - 50:i].mean()
        if c[i] > top and av > 0 and v[i] >= cfg["w_bo_vol"] * av:
            if c[-1] > s150[-1] and ma_up and c[-1] >= top * (1 - cfg["w_setup_gap"]) and (mrs is None or mrs > -5):
                out["W2B"] = {"state": "breakout" if k == 1 else "hit", "pivot": round(top, 2), "baseLow": round(bot, 2),
                              "baseDepth": depth, "vol": round(float(v[i] / av), 1), "daysAgo": k - 1,
                              "mrs": None if mrs is None else round(mrs, 1)}
            break
    if "W2B" not in out:
        bo = base_ok(n)
        if bo and top_setup(c, bo[0], s150, cfg) and (mrs is None or (mrs20 is not None and mrs > mrs20)):
            out["W2B"] = {"state": "setup", "pivot": round(bo[0], 2), "baseLow": round(bo[1], 2), "baseDepth": bo[2],
                          "distPct": round((c[-1] / bo[0] - 1) * 100, 2), "mrs": None if mrs is None else round(mrs, 1)}
    # ---- Stage 4 breakdown (short) ----
    for k in range(1, cfg["w_recent"] + 1):
        i = n - k
        bo = base_ok(i)
        if not bo:
            continue
        top, bot, depth = bo
        if c[i] < bot:
            av = v[i - 50:i].mean()
            if c[-1] < s150[-1] and ma_dn and c[-1] <= bot * (1 + cfg["w_setup_gap"]) and (mrs is None or mrs < 0):
                out["W4B"] = {"state": "breakout" if k == 1 else "hit", "support": round(bot, 2), "baseTop": round(top, 2),
                              "baseDepth": depth, "vol": round(float(v[i] / av), 1) if av > 0 else None, "daysAgo": k - 1,
                              "mrs": None if mrs is None else round(mrs, 1)}
            break
    if "W4B" not in out:
        bo = base_ok(n)
        if bo and bo[1] <= c[-1] <= bo[1] * (1 + cfg["w_setup_gap"]) and c[-1] < s150[-1] and ma_dn and (mrs is None or mrs < 0):
            out["W4B"] = {"state": "setup", "support": round(bo[1], 2), "baseTop": round(bo[0], 2), "baseDepth": bo[2],
                          "distPct": round((c[-1] / bo[1] - 1) * 100, 2), "mrs": None if mrs is None else round(mrs, 1)}
    return out


def top_setup(c, top, s150, cfg):
    """Outlined Stage 2 setup: just under the base top, above a 30-week MA that has stopped falling."""
    return top * (1 - cfg["w_setup_gap"]) <= c[-1] <= top and c[-1] > s150[-1] and s150[-1] >= s150[-6] * 0.998


def detect_ppv(o, h, l, c, v, cfg=CFG):
    """Morales & Kacher pocket pivot: an up day whose volume beats every down day's volume of the
    prior 10 sessions, coming off the 10-day (or 50-day) line in a constructive stock, not extended."""
    n = len(c)
    if n < 60 or c[-1] <= c[-2]:
        return None
    rng = h[-1] - l[-1]
    if rng <= 0 or (c[-1] - l[-1]) / rng < 0.5:
        return None
    L = cfg["ppv_lookback"]
    downs = [v[j] for j in range(n - 1 - L, n - 1) if c[j] < c[j - 1]]
    if not downs or v[-1] <= max(downs):
        return None
    s10, s50 = sma(c, 10)[-1], sma(c, 50)
    if not (np.isfinite(s10) and np.isfinite(s50[-1])):
        return None
    ma = None
    if c[-1] > s10 and c[-1] / s10 - 1 <= cfg["ppv_max_ext"] and l[-1] <= s10 * (1 + cfg["ppv_ma_touch"]) \
            and c[-1] > s50[-1] and s50[-1] >= s50[-11]:
        ma = "10-day"
    elif c[-1] > s50[-1] and l[-1] <= s50[-1] * (1 + cfg["ppv_ma_touch"]) and c[-1] / s50[-1] - 1 <= cfg["ppv_max_ext"]:
        ma = "50-day"
    if not ma:
        return None
    return {"state": "breakout", "ma": ma, "volVsDown": round(float(v[-1] / max(downs)), 2),
            "ext10": round((c[-1] / s10 - 1) * 100, 1)}


def detect_bgu(o, h, l, c, v, cfg=CFG):
    """Morales & Kacher buyable gap-up: a gap of at least 0.75 x the 40-day ATR on 1.5x+ average volume.
    Stays buyable while it holds the gap day's intraday low (their stop)."""
    n = len(c)
    if n < 60:
        return None
    for k in range(1, cfg["bgu_recent"] + 1):
        i = n - k
        a40 = atr(h[:i], l[:i], c[:i], 40)
        av = v[i - 50:i].mean()
        gap = o[i] - c[i - 1]
        if a40 > 0 and av > 0 and gap >= cfg["bgu_atr_mult"] * a40 and v[i] >= cfg["bgu_vol"] * av:
            if c[i:].min() < l[i]:
                return None          # closed below the gap day's low: no longer buyable
            return {"state": "breakout" if k == 1 else "hit", "idx": i, "gapPct": round((o[i] / c[i - 1] - 1) * 100, 1),
                    "gapAtr": round(float(gap / a40), 2), "vol": round(float(v[i] / av), 1), "stop": round(float(l[i]), 2),
                    "daysAgo": k - 1}
    return None



def technical_pass(bars: dict[str, pd.DataFrame], names: dict[str, str], cfg=CFG, bench: pd.DataFrame | None = None):
    """bench = SPY bars, used for the RS line and down-day strength."""
    bclose = bench["Close"] if bench is not None and len(bench) else None
    rows = []
    for t, df in bars.items():
        if len(df) < cfg["min_bars"]:
            continue
        o, h, l, c, v = (df[k].to_numpy(float) for k in ("Open", "High", "Low", "Close", "Volume"))
        if c[-1] < cfg["min_price"]:
            continue
        dv20 = float((c[-20:] * v[-20:]).mean())
        if dv20 < cfg["min_dollar_vol"]:
            continue
        rows.append({
            "ticker": t, "name": names.get(t, ""), "o": o, "h": h, "l": l, "c": c, "v": v,
            "date": df.index[-1], "dates": df.index, "dv20": dv20,
            "adr": float((h[-20:] / l[-20:]).mean() - 1) * 100,
            "r1d": ret(c, 1), "r1w": ret(c, 5), "r1": ret(c, 21), "r3": ret(c, 63), "r6": ret(c, 126),
            "rsRaw": _raw_rs(c), "raw5": _raw_rs(c, 5), "raw20": _raw_rs(c, 20),
            "atrRatio": atr(h, l, c, 5) / max(atr(h, l, c, 20), 1e-9),
            "spy": bclose.reindex(df.index).ffill().to_numpy(float) if bclose is not None else None,
        })
    if not rows:
        return [], 0, None, []
    df = pd.DataFrame(rows)
    df["rs"] = pct_rank(df["rsRaw"])
    df["rs5"], df["rs20"] = pct_rank(df["raw5"]), pct_rank(df["raw20"])
    df["mom"] = pd.concat([pct_rank(df["r1"]), pct_rank(df["r3"]), pct_rank(df["r6"])], axis=1).max(axis=1)
    df["p1d"], df["p1w"], df["p1m"] = pct_rank(df["r1d"]), pct_rank(df["r1w"]), pct_rank(df["r1"])
    as_of = str(pd.Timestamp(df["date"].max()).date())
    uni = [{"ticker": r["ticker"], "close": float(r["c"][-1]), "r1d": r["r1d"], "r1w": r["r1w"], "r1": r["r1"],
            "rs": int(r["rs"]), "rsRaw": r["rsRaw"], "stage": (weinstein_stage(r["c"]) or {}).get("stage", "")}
           for r in df.to_dict("records")]

    out = []
    for r in df.to_dict("records"):
        o, h, l, c, v = r["o"], r["h"], r["l"], r["c"], r["v"]
        rs = r["rs"]
        s50, s150, s200 = sma(c, 50), sma(c, 150), sma(c, 200)
        hi52, lo52 = float(h[-252:].max()), float(l[-252:].min())
        b: dict[str, dict] = {}

        if r["mom"] >= cfg["kq_min_mom_pct"]:
            kq = detect_kq(o, h, l, c, v, r["adr"], cfg)
            if kq:
                b["KQ"] = kq

        if len(c) >= 222 and not np.isnan(s200[-22]):
            if (c[-1] > s150[-1] and c[-1] > s200[-1] and s150[-1] > s200[-1]
                    and s200[-1] > s200[-22] and s50[-1] > s150[-1] and c[-1] > s50[-1]
                    and c[-1] >= lo52 * (1 + cfg["mm_above_low"])
                    and c[-1] >= hi52 * (1 - cfg["mm_from_high"]) and rs >= cfg["mm_min_rs"]):
                b["MM"] = {"state": "hit", "fromHigh": round((c[-1] / hi52 - 1) * 100, 1),
                           "aboveLow": round((c[-1] / lo52 - 1) * 100, 1)}

        if c[-1] >= cfg["kell_min_price"] and r["dv20"] >= cfg["kell_min_dvol"]:
            kb = detect_kell(o, h, l, c, v, r["adr"], cfg)
            if rs < cfg["kell_min_rs"]:
                kb.pop("KELL", None)
                kb.pop("SNORT", None)
            b.update(kb)
        vcp = detect_vcp(o, h, l, c, v, r["adr"], cfg)
        if vcp:
            b["VCP"] = vcp
        for code, fn in (("CWH", detect_cwh), ("FB", detect_fb), ("PP", detect_pp)):
            res = fn(o, h, l, c, v, cfg)
            if res:
                b[code] = res
        ps = detect_pshort(o, h, l, c, v, r["adr"], cfg)
        if ps:
            b["PSHORT"] = ps
        ep = detect_ep(o, h, l, c, v, cfg)
        if ep:
            ep["date"] = str(pd.Timestamp(r["dates"][ep.pop("idx")]).date())
            b["EP"] = ep
        b.update(detect_weinstein(o, h, l, c, v, r["spy"], cfg))
        if rs >= cfg["ppv_min_rs"]:
            ppv = detect_ppv(o, h, l, c, v, cfg)
            if ppv:
                b["PPV"] = ppv
        bgu = detect_bgu(o, h, l, c, v, cfg)
        if bgu:
            bgu["date"] = str(pd.Timestamp(r["dates"][bgu.pop("idx")]).date())
            b["BGU"] = bgu
        peg = detect_peg(o, h, l, c, v, cfg)
        if peg:
            peg["date"] = str(pd.Timestamp(r["dates"][peg.pop("idx")]).date())
            b["PEG"] = peg

        g1 = c[-1] / c[-2] - 1
        if g1 >= cfg["sb4_min_gain"] and v[-1] > v[-2] and v[-1] >= cfg["sb4_min_vol"]:
            b["SB4"] = {"state": "hit", "chg": round(g1 * 100, 1), "volVsPrior": round(v[-1] / v[-2], 2)}
        gw = c[-1] / c[-6] - 1
        if gw >= cfg["sbw_min_gain"]:
            b["SBW"] = {"state": "hit", "weekChg": round(gw * 100, 1)}
        if v[-1] >= cfg["sb9_min_vol"] and c[-1] > c[-2]:
            b["SB9"] = {"state": "hit", "volM": round(v[-1] / 1e6, 1)}
        if min(r["p1w"], r["p1m"]) >= cfg["c97_pct"]:
            b["97C"] = {"state": "hit", "p1d": int(r["p1d"]), "p1w": int(r["p1w"]), "p1m": int(r["p1m"])}
        hi_idx = int(np.argmax(h[-252:]))
        days_since_high = min(252, len(h)) - 1 - hi_idx
        if days_since_high < cfg["w52_days"]:
            b["52W"] = {"state": "hit", "daysAgo": int(days_since_high), "high": round(hi52, 2)}
        if v[-1] >= v[-252:].max():
            b["HV"] = {"state": "hit", "years": 1, "volM": round(v[-1] / 1e6, 1)}

        # ---- Relative strength ----
        rs_d5, rs_d20 = int(rs - r["rs5"]), int(rs - r["rs20"])
        if rs >= cfg["rsup_min_rs"] and rs_d20 >= cfg["rsup_min_gain"]:
            b["RSUP"] = {"state": "hit", "from": int(r["rs20"]), "gain": rs_d20}
        rs_line, dds = None, None
        spy = r["spy"]
        if spy is not None and np.isfinite(spy[-1]) and spy[-1] > 0:
            rl = c / spy
            win = rl[-252:]
            win = win[np.isfinite(win)]
            if len(win) > 60:
                rl_hi = float(win.max())
                if rl[-1] >= rl_hi * 0.999:
                    price_gap = 1 - c[-1] / hi52
                    lead = bool(price_gap >= cfg["rsnh_lead_gap"])
                    b["RSNH"] = {"state": "breakout" if lead else "hit", "lead": lead,
                                 "priceFromHigh": round(-price_gap * 100, 1)}
                tail = rl[-60:]
                rs_line = [round(float(x / tail[0] * 100), 2) if np.isfinite(x) else None for x in tail]
                rs_line_vs_high = round((rl[-1] / rl_hi - 1) * 100, 1)
            sr = c[-25:] / c[-26:-1] - 1
            mr = spy[-25:] / spy[-26:-1] - 1
            mask = mr <= -cfg["dds_market_drop"]
            nd = int(mask.sum())
            if nd >= 1:
                cap = float(sr[mask].sum() / mr[mask].sum() * 100)
                dds = {"days": nd, "upDays": int((sr[mask] > 0).sum()), "capture": round(cap),
                       "stockSum": round(float(sr[mask].sum()) * 100, 1), "spySum": round(float(mr[mask].sum()) * 100, 1)}
                if nd >= cfg["dds_min_days"] and cap <= cfg["dds_max_capture"] and c[-1] > s50[-1] and rs >= cfg["rsup_min_rs"]:
                    b["DDS"] = {"state": "hit", **dds}

        on_cand = c[-1] >= hi52 * (1 - cfg["on_from_high"]) and rs >= cfg["on_min_rs"] and c[-1] > s50[-1]
        tml_cand = r["dv20"] >= cfg["tml_dollar_vol"] and rs >= cfg["tml_min_rs"] and c[-1] > s50[-1]
        if not b and not on_cand and not tml_cand:
            continue

        pivot = (b.get("KQ", {}).get("pivot") or b.get("VCP", {}).get("pivot") or b.get("CWH", {}).get("pivot")
                 or b.get("FB", {}).get("pivot") or b.get("PP", {}).get("pivot") or b.get("W2B", {}).get("pivot")
                 or b.get("PEG", {}).get("gapHigh") or float(h[-21:-1].max()))
        adr_px = c[-1] * r["adr"] / 100
        dist_adr = (c[-1] - pivot) / adr_px if adr_px > 0 else 9
        prox = 100 * min(max(1 - abs(dist_adr) / 3, 0), 1)
        tight = 100 * min(max(1.25 - r["atrRatio"], 0), 1)
        score = int(round(min(max(0.45 * rs + 0.35 * prox + 0.20 * tight, 1), 99)))

        out.append({
            "ticker": r["ticker"], "name": r["name"],
            "close": round(float(c[-1]), 2), "chg": round(g1 * 100, 2),
            "weekChg": round(gw * 100, 1), "dollarVol": round(r["dv20"] / 1e6, 1),
            "adr": round(r["adr"], 2), "rs": int(rs), "score": score,
            "pivot": round(float(pivot), 2), "pivotDistAdr": round(float(dist_adr), 2),
            "tightness": int(round(tight)),
            "ret1m": round(r["r1"] * 100, 1), "ret3m": round(r["r3"] * 100, 1),
            "stage": weinstein_stage(c),
            "rs5": int(r["rs5"]), "rs20": int(r["rs20"]), "rsLine": rs_line, "downDays": dds,
            "rsLineVsHigh": rs_line_vs_high if rs_line else None,
            "fromHigh": round((c[-1] / hi52 - 1) * 100, 1),
            "rvol": round(float(v[-1] / v[-51:-1].mean()), 2) if v[-51:-1].mean() > 0 else None,
            "ext10": round((c[-1] / ema(c, 10)[-1] - 1) * 100, 1),
            "ext20": round((c[-1] / ema(c, 20)[-1] - 1) * 100, 1),
            "ext50": round((c[-1] / s50[-1] - 1) * 100, 1) if np.isfinite(s50[-1]) else None,
            "shortFloat": None, "shortRatio": None, "newIn": [], "isNew": False,
            "sector": None, "industry": None, "sectorEtf": None, "marketCap": None, "erDays": None,
            "badges": b, "_on": on_cand, "_tml": tml_cand,
            "spark": [round(float(x), 2) for x in c[-60:]],
        })
    return out, len(df), as_of, uni


def apply_info(cands: list[dict], info: dict[str, dict], as_of: str, etf_chg: dict, cfg=CFG,
               profiles: dict | None = None):
    asof_d = dt.date.fromisoformat(as_of)
    profiles = profiles or {}
    keep = []
    for s in cands:
        i = dict(profiles.get(s["ticker"]) or {})
        i.update({k: v for k, v in (info.get(s["ticker"]) or {}).items() if v is not None})
        mc = i.get("marketCap") or (i["shares"] * s["close"] if i.get("shares") else None)
        if mc and mc < cfg["min_mcap"]:
            continue
        s["marketCap"] = round(mc / 1e9, 2) if mc else None
        s["sector"], s["industry"] = i.get("sector"), i.get("industry")
        if i.get("name") and not s["name"]:
            s["name"] = i["name"]
        etf = SECTOR_ETF.get(s["sector"] or "")
        if etf:
            s["sectorEtf"] = {"sym": etf, "chg": etf_chg.get(etf)}
        for ts in i.get("earningsTs") or []:
            d = (dt.datetime.fromtimestamp(ts, dt.timezone.utc).date() - asof_d).days
            if 0 <= d <= cfg["er_max_days"]:
                s["erDays"] = d
                break
        if i.get("shortFloat") is not None:
            s["shortFloat"] = round(i["shortFloat"] * 100, 1)
        if i.get("shortRatio") is not None:
            s["shortRatio"] = round(i["shortRatio"], 1)
        eps, sales = i.get("epsGrowth"), i.get("salesGrowth")
        if s["_on"] and eps is not None and sales is not None \
                and eps >= cfg["on_eps_growth"] and sales >= cfg["on_sales_growth"]:
            s["badges"]["ON"] = {"state": "hit", "epsGrowth": round(eps * 100), "salesGrowth": round(sales * 100)}
        if s["_tml"] and sales is not None and sales >= cfg["tml_sales_growth"]:
            s["badges"]["TML"] = {"state": "hit", "salesGrowth": round(sales * 100), "dollarVol": s["dollarVol"]}
        if s["badges"]:
            keep.append(s)
    return keep


def kell_focus(stocks: list[dict], groups: dict, cfg=CFG) -> None:
    """Pick the best Kell buy setups (max 12): RS, industry group strength, tightness and
    closeness to the trigger. Earnings within a few days pushes a stock down the list."""
    ind_score = {ind["name"]: ind["score"] for sec in (groups or {}).get("sectors", [])
                 for th in sec["themes"] for ind in th["industries"]}
    ranked = []
    for s in stocks:
        k = s["badges"].get("KELL")
        if not k or s["score"] < cfg["kell_focus_min_score"]:
            continue
        grp = ind_score.get(s.get("industry"), 50.0)
        adr_px = s["close"] * s["adr"] / 100
        trig = k.get("trigger") or s["close"]
        d = abs(s["close"] - trig) / adr_px if adr_px > 0 else 3
        prox = 100 * max(0.0, 1 - d / 3)
        tight = s.get("tightness", 50)
        if k["phase"] == "BB":
            tight = max(tight, 100 * (1 - k["baseDepth"] / (cfg["kell_bb_max_depth"] * 100)))
        fs = 0.30 * s["rs"] + 0.20 * grp + 0.15 * tight + 0.15 * prox + 0.20 * s["score"]
        er = s.get("erDays")
        er_soon = er is not None and er <= cfg["kell_focus_er_days"]
        if er_soon:
            fs -= 30
        ranked.append((fs, s, grp, prox, er_soon))
    ranked.sort(key=lambda x: -x[0])
    for i, (fs, s, grp, prox, er_soon) in enumerate(ranked[: cfg["kell_focus_n"]]):
        k = s["badges"]["KELL"]
        s["badges"]["KFOCUS"] = {"state": k["state"], "phase": k["phase"], "rank": i + 1,
                                 "focus": int(round(fs)), "group": int(round(grp)),
                                 "prox": int(round(prox)), "trigger": k.get("trigger"), "erSoon": er_soon}


def cap_per_scan(stocks: list[dict], cfg=CFG) -> list[dict]:
    for s in stocks:
        for code, floor in cfg["min_price_by_scan"].items():
            if s["close"] < floor:
                s["badges"].pop(code, None)
    stocks = [s for s in stocks if s["badges"]]
    chosen = set()
    for code, _ in SCANS:
        members = sorted((s for s in stocks if code in s["badges"]), key=lambda s: (-s["score"], -s["rs"]))
        chosen.update(s["ticker"] for s in members[: cfg["per_scan_max"]])
    out = [s for s in stocks if s["ticker"] in chosen]
    for s in out:
        s.pop("_on", None)
        s.pop("_tml", None)
    return sorted(out, key=lambda s: (-s["score"], -s["rs"]))


# --------------------------------------------------------------------------
# Company profile cache (sector / industry / shares) for the whole universe
# --------------------------------------------------------------------------
PROFILE_KEYS = ("sector", "industry", "name", "shares")


def load_profiles() -> dict:
    try:
        return json.loads((DATA / "profiles.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_profiles(profiles: dict) -> None:
    (DATA / "profiles.json").write_text(json.dumps(profiles, separators=(",", ":")), encoding="utf-8")


def merge_profiles(profiles: dict, info: dict, today: str) -> None:
    for t, i in info.items():
        if i and (i.get("sector") or i.get("industry")):
            profiles[t] = {k: i.get(k) for k in PROFILE_KEYS} | {"updated": today}


def refresh_profiles(profiles: dict, tickers: list[str], fetch, cfg=CFG) -> int:
    """Fetch profiles for liquid stocks we don't know yet (or that are stale), up to a nightly budget."""
    today = dt.date.today()
    def age(t):
        u = (profiles.get(t) or {}).get("updated")
        return 10_000 if not u else (today - dt.date.fromisoformat(u)).days
    todo = sorted((t for t in tickers if age(t) > cfg["profile_max_age_days"]), key=age, reverse=True)
    todo = todo[: cfg["profile_budget"]]
    if todo:
        merge_profiles(profiles, fetch(todo), today.isoformat())
    return len(todo)


# --------------------------------------------------------------------------
# Groups: Sector -> Theme -> Industry, scored on 1-week and 1-month strength
# --------------------------------------------------------------------------
THEME_RULES = {
    "Technology": [("Semiconductors", ["semiconductor"]), ("Software", ["software"]),
                   ("IT Services", ["information technology"]), ("Solar", ["solar"]),
                   ("Hardware & Electronics", [""])],
    "Healthcare": [("Biotechnology", ["biotech"]), ("Pharmaceuticals", ["drug manufacturers", "pharmaceutical"]),
                   ("Healthcare - Services & Devices", [""])],
    "Consumer Cyclical": [("Autos", ["auto"]), ("Travel & Hospitality", ["travel", "lodging", "resorts", "gambling"]),
                          ("Housing", ["residential construction"]), ("Consumer Discretionary", [""])],
    "Communication Services": [("Telecom", ["telecom"]), ("Internet & Media", [""])],
    "Financial Services": [("Banks", ["bank"]), ("Insurance", ["insurance"]),
                           ("Credit & Lending", ["credit", "mortgage"]), ("Capital Markets", [""])],
    "Industrials": [("Aerospace & Defense", ["aerospace"]),
                    ("Transportation", ["airline", "trucking", "railroad", "marine", "freight", "airport"]),
                    ("Machinery & Equipment", ["machinery", "electrical equipment", "tools", "metal fabrication"]),
                    ("Construction & Engineering", ["construction", "building", "infrastructure"]),
                    ("Business Services", [""])],
    "Energy": [("Coal & Uranium", ["coal", "uranium"]), ("Oil & Gas", [""])],
    "Basic Materials": [("Metals & Mining", ["gold", "silver", "copper", "metals", "steel", "aluminum", "mining"]),
                        ("Chemicals", ["chemical", "agricultural"]),
                        ("Paper & Packaging", ["paper", "lumber", "packaging"]), ("Building Materials", [""])],
    "Consumer Defensive": [("Food & Beverage", ["food", "beverage", "confection", "farm"]),
                           ("Household & Personal", ["household"]), ("Tobacco", ["tobacco"]),
                           ("Education", ["education"]), ("Retail - Defensive", [""])],
    "Real Estate": [("REITs", ["reit"]), ("Real Estate Services", [""])],
    "Utilities": [("Utilities", [""])],
}


def theme_for(sector: str, industry: str) -> str:
    ind = (industry or "").lower()
    for theme, keys in THEME_RULES.get(sector, []):
        if any(k in ind for k in keys):
            return theme
    return sector or "Other"


def compute_groups(uni: list[dict], profiles: dict, scan_tickers: set, cfg=CFG) -> dict:
    rows = []
    for u in uni:
        p = profiles.get(u["ticker"]) or {}
        if p.get("sector") and p.get("industry"):
            rows.append(u | {"sector": p["sector"], "industry": p["industry"],
                             "theme": theme_for(p["sector"], p["industry"])})
    coverage = round(100 * len(rows) / max(len(uni), 1))
    if not rows:
        return {"coverage": coverage, "sectors": []}
    df = pd.DataFrame(rows)

    def level(keys):
        g = df.groupby(keys).agg(wkRet=("r1w", "mean"), mthRet=("r1", "mean"), n=("ticker", "size")).reset_index()
        g = g[g["n"] >= (cfg["group_min_size"] if "industry" in keys else 1)].copy()
        g["wk"] = pct_rank(g["wkRet"]).astype(int)
        g["mth"] = pct_rank(g["mthRet"]).astype(int)
        g["score"] = (0.5 * g["wk"] + 0.5 * g["mth"]).round(1)
        return g

    sec, th, ind = level(["sector"]), level(["sector", "theme"]), level(["sector", "theme", "industry"])
    out = []
    for _, sr in sec.sort_values("score", ascending=False).iterrows():
        themes = []
        for _, tr in th[th.sector == sr.sector].sort_values("score", ascending=False).iterrows():
            inds = []
            for _, ir in ind[(ind.sector == sr.sector) & (ind.theme == tr.theme)].sort_values("score", ascending=False).iterrows():
                m = df[(df.industry == ir.industry) & (df.rs >= cfg["leader_min_rs"]) & df.stage.str.startswith("2")]
                leaders = [{"t": r.ticker, "chg": round(r.r1d * 100, 1), "rs": int(r.rs), "scan": r.ticker in scan_tickers}
                           for r in m.sort_values("rs", ascending=False).head(15).itertuples()]
                inds.append({"name": ir.industry, "score": float(ir.score), "wk": int(ir.wk), "mth": int(ir.mth),
                             "n": int(ir.n), "leaders": leaders})
            if inds:
                themes.append({"name": tr.theme, "score": float(tr.score), "wk": int(tr.wk), "mth": int(tr.mth),
                               "industries": inds})
        if themes:
            out.append({"name": sr.sector, "score": float(sr.score), "wk": int(sr.wk), "mth": int(sr.mth),
                        "themes": themes})
    return {"coverage": coverage, "sectors": out}


def market_table(etf_bars: dict[str, pd.DataFrame]) -> list[dict]:
    return [r for r in (market_pulse(nm, sym, etf_bars.get(sym)) for nm, sym in
                        (("Nasdaq 100", "QQQ"), ("S&P 500", "SPY"), ("Russell 2000", "IWM"))) if r]


def etf_table(etf_bars: dict[str, pd.DataFrame], uni: list[dict]) -> dict:
    """Stage + RS (vs. the stock universe) for index and sector ETFs."""
    dist = np.sort(np.array([u["rsRaw"] for u in uni])) if uni else np.array([0.0])

    def row(name, sym):
        df = etf_bars.get(sym)
        if df is None or len(df) < 30:
            return None
        c = df["Close"].to_numpy(float)
        raw = 0.4 * ret(c, 63) + 0.2 * ret(c, 126) + 0.2 * ret(c, 189) + 0.2 * ret(c, 252)
        rs = int(round(min(max(np.searchsorted(dist, raw) / len(dist) * 98 + 1, 1), 99)))
        return {"name": name, "sym": sym, "stage": (weinstein_stage(c) or {}).get("stage"), "rs": rs,
                "chg": round(ret(c, 1) * 100, 2), "wk": round(ret(c, 5) * 100, 1), "mth": round(ret(c, 21) * 100, 1)}

    order = {"2": 0, "1": 1, "3": 2, "4": 3}
    sectors = [r for r in (row(n, s) for n, s in SECTOR_ETF.items()) if r]
    sectors.sort(key=lambda r: (order.get((r["stage"] or "9")[0], 9), -r["rs"]))
    return {"indexes": [r for r in (row(n, s) for n, s in INDEX_ETF.items()) if r], "sectors": sectors,
            "pulse": market_table(etf_bars)}


def etf_changes(bars: dict[str, pd.DataFrame]) -> dict[str, float]:
    out = {}
    for sym in ALL_ETFS:
        df = bars.get(sym)
        if df is not None and len(df) > 1:
            c = df["Close"].to_numpy(float)
            out[sym] = round((c[-1] / c[-2] - 1) * 100, 2)
    return out


def mark_changes(stocks: list[dict], as_of: str) -> dict:
    """Compare with the most recent earlier scan: tag what's new and list what dropped off each scan."""
    hist = DATA / "history"
    prev_files = sorted(p for p in hist.glob("*.json") if p.stem < as_of) if hist.exists() else []
    if not prev_files:
        return {"prevDate": None, "dropped": {}}
    try:
        prev = json.loads(prev_files[-1].read_text(encoding="utf-8"))
    except Exception:
        return {"prevDate": None, "dropped": {}}
    prev_map, prev_all = {}, set()
    for ps in prev.get("stocks", []):
        prev_all.add(ps["ticker"])
        for code in ps.get("badges", {}):
            prev_map.setdefault(code, set()).add(ps["ticker"])
    cur_map = {}
    for s in stocks:
        s["isNew"] = s["ticker"] not in prev_all
        s["newIn"] = [c for c in s["badges"] if s["ticker"] not in prev_map.get(c, set())]
        for code in s["badges"]:
            cur_map.setdefault(code, set()).add(s["ticker"])
    dropped = {code: sorted(tk - cur_map.get(code, set()))[:40] for code, tk in prev_map.items()}
    return {"prevDate": prev_files[-1].stem, "dropped": {k: v for k, v in dropped.items() if v}}


def write_output(stocks, universe_n, scanned_n, as_of, etf_chg, demo=False, cfg=CFG,
                 groups=None, etfs=None) -> Path:
    for s in stocks:
        if s["ticker"] in EXCHANGES:
            s["exch"] = EXCHANGES[s["ticker"]]
    changes = mark_changes(stocks, as_of)
    counts = {code: sum(code in s["badges"] for s in stocks) for code, _ in SCANS}
    payload = {
        "version": 2,
        "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "asOf": as_of, "demo": demo, "universe": universe_n, "scanned": scanned_n,
        "count": len(stocks), "sectorEtfs": etf_chg, "prevDate": changes["prevDate"], "dropped": changes["dropped"],
        "groups": groups or {"coverage": 0, "sectors": []}, "etfs": etfs or {"indexes": [], "sectors": []},
        "scans": [{"code": c, "name": n, "count": counts[c]} for c, n in SCANS],
        "config": cfg, "stocks": stocks,
    }
    hist = DATA / "history"
    hist.mkdir(parents=True, exist_ok=True)
    save_data("latest", payload)
    save_data(f"history/{as_of}", payload)
    files = sorted(hist.glob("*.json"), reverse=True)
    for old in files[cfg["history_keep"]:]:
        old.unlink()
        old.with_suffix(".js").unlink(missing_ok=True)
    save_data("index", {"dates": [p.stem for p in files[: cfg["history_keep"]]]})
    return DATA / "latest.json"


def save_data(name: str, obj) -> None:
    """Write data/<name>.json (for a web server) and data/<name>.js (so index.html
    also works when opened straight from disk, with no server at all)."""
    text = json.dumps(obj, separators=(",", ":"))
    path = DATA / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.with_suffix(".js").write_text(
        f"window.MT_DATA=window.MT_DATA||{{}};window.MT_DATA[{json.dumps(name)}]={text};\n", encoding="utf-8")


def write_status(ok: bool, message: str, provider: str, token_days_left=None) -> None:
    save_data("status", {
        "lastRun": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "ok": ok, "message": message, "provider": provider,
        "tokenDaysLeft": None if token_days_left is None else round(token_days_left, 1),
    })


# --------------------------------------------------------------------------
# Demo data (synthetic) for previewing the page without network access
# --------------------------------------------------------------------------
def make_demo_bars(seed: int = 7):
    rng = np.random.default_rng(seed)
    n = 300
    days = pd.bdate_range(end=pd.Timestamp("2026-12-11"), periods=n)
    bars, names = {}, {}

    def frame(close, vol, gap_at=None):
        close = np.asarray(close, float)
        o = np.concatenate([[close[0]], close[:-1]]) * (1 + rng.normal(0, 0.003, len(close)))
        if gap_at is not None:
            o[gap_at] = close[gap_at - 1] * 1.16
            close[gap_at] = o[gap_at] * 1.03
        spread = np.abs(rng.normal(0.03, 0.007, len(close)))
        hi = np.maximum(o, close) * (1 + spread / 2)
        lo = np.minimum(o, close) * (1 - spread / 2)
        return pd.DataFrame({"Open": o, "High": hi, "Low": lo, "Close": close, "Volume": vol}, index=days)

    for j in range(400):
        p = 40 * np.exp(np.cumsum(rng.normal(0.0006, 0.02, n)))
        vol = rng.uniform(1e6, 3e6, n)
        if j % 9 == 0:
            p[-1] = p[-2] * 1.055
            vol[-1] = vol[-2] * 1.8
        if j % 23 == 0:
            vol[-1] = 1.2e7
            p[-1] = p[-2] * 1.02
        if j % 37 == 0:
            p[-5:] = p[-6] * np.linspace(1.05, 1.24, 5)
        t = f"BG{j:03d}"
        bars[t], names[t] = frame(p, vol), f"Background {j}"

    def flag(breakout, base, run=0.7):
        p = np.empty(n)
        p[: n - 40 - base] = 30 * np.exp(np.cumsum(rng.normal(0.0008, 0.012, n - 40 - base)))
        start = p[n - 41 - base]
        p[n - 40 - base : n - base] = start * np.linspace(1.01, 1 + run, 40)
        top = p[n - base - 1]
        p[n - base :] = top * (0.96 + 0.02 * np.sin(np.linspace(0, 3, base)))
        p[-1] = top * (1.06 if breakout else 0.985)
        vol = rng.uniform(2e6, 3e6, n)
        if breakout:
            vol[-1] = 7e6
        return p, vol

    for t, nm, bo, base in [("DKQA", "Demo Flag Setup Inc", False, 12), ("DKQB", "Demo Flag Breakout Corp", True, 10),
                            ("DKQC", "Demo Momentum Leader", False, 15)]:
        p, vol = flag(bo, base)
        bars[t], names[t] = frame(p, vol), nm

    p = 20 * np.exp(np.cumsum(np.full(n, 0.003)))
    p[-25:-1] = p[-26] * (0.97 + 0.025 * np.abs(np.sin(np.linspace(0, 6, 24))))
    p[-2], p[-1] = p[-26] * 1.06, p[-26] * 1.07
    vol = rng.uniform(2e6, 3e6, n)
    vol[-2] = 6e6
    bars["DDBX"], names["DDBX"] = frame(p, vol), "Demo Darvas Systems"

    p = 50 * np.exp(np.cumsum(rng.normal(0.0005, 0.012, n)))
    p[-8:] = p[-9] * np.linspace(1.17, 1.24, 8)
    vol = rng.uniform(2e6, 3e6, n)
    vol[-8] = 1.4e7
    bars["DPEG"], names["DPEG"] = frame(p, vol, gap_at=n - 8), "Demo Earnings Gap Ltd"

    seg = lambda a, b, k: list(np.linspace(a, b, k))
    # VCP: uptrend, then 20% -> 11% -> 5% pullbacks with volume drying up
    vc = seg(30, 100, n - 38) + seg(100, 80, 6) + seg(80, 98, 8) + seg(98, 88, 5) + seg(88, 97, 6) + seg(97, 92.5, 4) + seg(92.5, 96.5, 5) + [96.6, 96.4, 96.5, 96.6]
    vv = np.r_[np.full(n - 5, 3e6), np.full(5, 1.5e6)]
    dv = frame(vc, vv)
    dv["Open"] = np.r_[vc[0], vc[:-1]]
    dv["High"] = np.maximum(dv["Open"], dv["Close"]) * 1.006
    dv["Low"] = np.minimum(dv["Open"], dv["Close"]) * 0.994
    bars["DVCP"], names["DVCP"] = dv, "Demo Contraction Co"
    # Episodic Pivot: sleepy for months, then a 15% gap on 6x volume two days ago
    ec = seg(40, 42, n - 3) + [49.0, 49.8, 50.4]
    ev = np.r_[np.full(n - 3, 2e6), [1.2e7, 4e6, 3e6]]
    bars["DEPV"], names["DEPV"] = frame(ec, ev), "Demo Episodic Pivot Inc"
    bars["DEPV"].iloc[-3, 0] = 48.6
    # Power Play: +120% in 6 weeks, then a 10-day flag
    pc = seg(20, 22, n - 40) + seg(22, 48, 30) + seg(48, 43, 5) + seg(43, 46.5, 5)
    bars["DPPL"], names["DPPL"] = frame(pc, np.full(n, 3e6)), "Demo Power Play Corp"
    # Parabolic: 8 straight up days, then the first red day
    rc = seg(25, 26, n - 9) + list(26 * np.cumprod(np.full(8, 1.08)))
    rc.append(rc[-1] * 0.95)
    bars["DPAR"], names["DPAR"] = frame(rc, np.full(n, 4e6)), "Demo Parabolic Holdings"
    bars["DPAR"].iloc[-1, 0] = rc[-2] * 1.01

    for sym in ALL_ETFS:
        bars[sym] = frame(100 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, n))), np.full(n, 5e6))
    return bars, names


def run_demo() -> None:
    rng = np.random.default_rng(3)
    bars, names = make_demo_bars()
    etf_chg = etf_changes(bars)
    etf_bars = {sym: bars.pop(sym) for sym in ALL_ETFS if sym in bars}
    cands, scanned, as_of, uni = technical_pass(bars, names, bench=etf_bars.get("SPY"))
    pairs = [("Technology", "Software - Infrastructure"), ("Technology", "Semiconductors"),
             ("Technology", "Software - Application"), ("Healthcare", "Biotechnology"),
             ("Healthcare", "Diagnostics & Research"), ("Healthcare", "Medical Devices"),
             ("Industrials", "Aerospace & Defense"), ("Industrials", "Security & Protection Services"),
             ("Consumer Cyclical", "Internet Retail"), ("Consumer Cyclical", "Apparel Retail"),
             ("Consumer Cyclical", "Restaurants"), ("Energy", "Oil & Gas Midstream"),
             ("Financial Services", "Capital Markets"), ("Financial Services", "Banks - Regional"),
             ("Communication Services", "Internet Content & Information"), ("Basic Materials", "Gold")]
    profiles, info = {}, {}
    for k, u in enumerate(uni):
        sec, ind = pairs[k % len(pairs)]
        profiles[u["ticker"]] = {"sector": sec, "industry": ind, "name": names.get(u["ticker"]),
                                 "shares": float(rng.uniform(5e7, 2e9)), "updated": "2026-12-11"}
    for s in cands:
        ts = (dt.datetime(2026, 12, 11, tzinfo=dt.timezone.utc) + dt.timedelta(days=int(rng.integers(1, 40)))).timestamp()
        info[s["ticker"]] = {"marketCap": float(rng.uniform(1.2e9, 3e11)), "epsGrowth": float(rng.uniform(-0.2, 0.9)),
                             "salesGrowth": float(rng.uniform(-0.05, 0.6)), "earningsTs": [ts]}
    stocks = cap_per_scan(apply_info(cands, info, as_of, etf_chg, profiles=profiles))
    groups = compute_groups(uni, profiles, {s["ticker"] for s in stocks})
    kell_focus(stocks, groups)
    etfs = etf_table(etf_bars, uni)
    rename = lambda t: "DM" + t[2:] if t.startswith("BG") else t
    for s in stocks:
        if s["ticker"].startswith("BG"):
            s["name"] = "Demo Stock " + s["ticker"][2:]
        s["ticker"] = rename(s["ticker"])
        if "PEG" in s["badges"]:
            s["badges"]["PEG"]["earnings"] = True
        if "HV" in s["badges"]:
            s["badges"]["HV"]["years"] = int(rng.choice([1, 3, 5]))
    for sec in groups["sectors"]:
        for th in sec["themes"]:
            for ind in th["industries"]:
                for ld in ind["leaders"]:
                    ld["t"] = rename(ld["t"])
    path = write_output(stocks, len(bars), scanned, as_of, etf_chg, demo=True, groups=groups, etfs=etfs)
    print(f"demo: {len(stocks)} stocks -> {path}")
    print({c: sum(c in s["badges"] for s in stocks) for c, _ in SCANS})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--provider", choices=["yahoo", "schwab"], default="yahoo",
                    help="where price bars come from (profiles/earnings always use Yahoo)")
    ap.add_argument("--log", action="store_true", help="append output to logs/scan.log")
    args = ap.parse_args()
    if args.log:
        (ROOT / "logs").mkdir(exist_ok=True)
        log = open(ROOT / "logs" / "scan.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
        print(f"\n===== {dt.datetime.now():%Y-%m-%d %H:%M:%S} =====")
    if args.demo:
        return run_demo()

    days_left = None
    try:
        days_left = run_scan(args)
        write_status(True, "Scan completed", args.provider, days_left)
    except Exception as e:
        msg = str(e)
        if isinstance(e, SchwabLoginExpired) or "refresh_token" in msg.lower() or "invalid_grant" in msg.lower():
            msg = "Schwab login expired. Double-click 'Relogin Schwab.bat', then 'Run Scan Now.bat'."
        write_status(False, msg, args.provider, days_left)
        print("ERROR:", msg)
        raise


def run_scan(args):
    t0 = time.time()
    names = load_universe()
    tickers = sorted(names)[: args.limit] if args.limit else sorted(names)
    print(f"universe: {len(tickers)} symbols")
    start = (dt.date.today() - dt.timedelta(days=CFG["history_days"])).isoformat()
    etfs = ALL_ETFS
    days_left, bars_fn = None, download_bars
    if args.provider == "schwab":
        import local_setup
        client = local_setup.get_client()
        days_left = local_setup.token_days_left(client)
        print(f"Schwab login valid for {days_left:.1f} more days")
        limiter = RateLimiter(110)
        tickers = schwab_prefilter(client, tickers, limiter=limiter)
        print(f"{len(tickers)} symbols pass the Schwab quote prefilter")
        bars_fn = lambda syms, st: schwab_bars(client, syms, st, limiter=limiter)
    bars = bars_fn(tickers + etfs, start)
    etf_chg = etf_changes(bars)
    etf_bars = {sym: (bars.get(sym) if sym in names else bars.pop(sym, None)) for sym in etfs}
    print(f"bars for {len(bars)} symbols ({time.time() - t0:.0f}s)")

    cands, scanned, as_of, uni = technical_pass(bars, names, bench=etf_bars.get("SPY"))
    if not cands:
        raise RuntimeError("No stocks passed the filters. Check the data download in logs/scan.log.")
    print(f"{scanned} liquid stocks, {len(cands)} candidates as of {as_of}; fetching profiles...")
    profiles = load_profiles()
    info = fetch_info([s["ticker"] for s in cands])
    merge_profiles(profiles, info, dt.date.today().isoformat())
    extra = refresh_profiles(profiles, [u["ticker"] for u in uni], fetch_info)
    save_profiles(profiles)
    print(f"profiles: {len(profiles)} cached, {extra} refreshed this run")
    stocks = cap_per_scan(apply_info(cands, info, as_of, etf_chg, profiles=profiles))
    print(f"{len(stocks)} stocks after market-cap filter ({time.time() - t0:.0f}s)")
    verify_earnings(stocks)
    extend_hv(stocks, (dt.date.today() - dt.timedelta(days=int(365.25 * 5) + 20)).isoformat(), bars_fn)
    groups = compute_groups(uni, profiles, {s["ticker"] for s in stocks})
    kell_focus(stocks, groups)
    etf_tab = etf_table({k: v for k, v in etf_bars.items() if v is not None}, uni)
    print(f"groups: {len(groups['sectors'])} sectors ranked, {groups['coverage']}% of stocks have profiles")
    path = write_output(stocks, len(tickers), scanned, as_of, etf_chg, groups=groups, etfs=etf_tab)
    print(f"wrote {path} in {time.time() - t0:.0f}s")
    return days_left


if __name__ == "__main__":
    main()
