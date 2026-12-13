#!/usr/bin/env python3
"""
MT Setup Scanner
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
    "kq_min_adr": 3.5, "kq_min_move": 0.30, "kq_move_lookback": 63,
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
    "peg_lookback": 40, "peg_min_gap": 0.10, "peg_vol_mult": 3.0, "peg_min_close_pos": 0.5,

    # Stockbee
    "sb4_min_gain": 0.04, "sb4_min_vol": 100_000,
    "sbw_min_gain": 0.20,
    "sb9_min_vol": 9_000_000,

    # Others
    "c97_pct": 97,
    "w52_days": 5,
    "er_max_days": 14,
}

SCANS = [
    ("KQ", "Qullamaggie"), ("MM", "Minervini Trend Template"), ("ON", "O'Neil"),
    ("DB", "Darvas Breakout"), ("PEG", "Power Earnings Gap"), ("SB4", "SB 4% Daily"),
    ("SBW", "SB 20% Weekly"), ("SB9", "SB 9M Movers"), ("97C", "97 Club"),
    ("TML", "Liquid Growth"), ("52W", "52-Week Highs"), ("HV", "Highest Volume"),
]

SECTOR_ETF = {
    "Technology": "XLK", "Healthcare": "XLV", "Financial Services": "XLF",
    "Consumer Cyclical": "XLY", "Consumer Defensive": "XLP", "Industrials": "XLI",
    "Energy": "XLE", "Utilities": "XLU", "Real Estate": "XLRE",
    "Basic Materials": "XLB", "Communication Services": "XLC",
}

BAD_NAME = re.compile(
    r"warrant|\bright(s)?\b|\bunits?\b|preferred|\bnotes?\b|debenture|\d+(\.\d+)?\s*%", re.I)


# --------------------------------------------------------------------------
# Data access (Yahoo / Nasdaq). Swap these out to change data providers.
# --------------------------------------------------------------------------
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
        for sym, name in zip(df[col], df["Security Name"].fillna("")):
            if any(ch in sym for ch in "$^~ =") or BAD_NAME.search(name):
                continue
            names[sym.replace(".", "-")] = name.split(" - ")[0].strip()
    return names


def download_bars(tickers: list[str], start: str, chunk: int = 200) -> dict[str, pd.DataFrame]:
    import yfinance as yf

    out: dict[str, pd.DataFrame] = {}
    for k in range(0, len(tickers), chunk):
        batch = tickers[k : k + chunk]
        df = None
        for attempt in range(3):
            try:
                df = yf.download(batch, start=start, interval="1d", auto_adjust=True,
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
                }
            except Exception:
                time.sleep(2)
        return t, {}

    with ThreadPoolExecutor(8) as ex:
        return dict(ex.map(one, tickers))


def verify_earnings(stocks: list[dict]) -> None:
    import yfinance as yf

    def check(s):
        peg = s["badges"]["PEG"]
        try:
            ed = yf.Ticker(s["ticker"]).get_earnings_dates(limit=16)
            if ed is None or ed.empty:
                return
            gap_day = pd.Timestamp(peg["date"]).date()
            peg["earnings"] = any(0 <= (gap_day - pd.Timestamp(x).date()).days <= 4 for x in ed.index)
        except Exception:
            pass

    with ThreadPoolExecutor(6) as ex:
        list(ex.map(check, [s for s in stocks if "PEG" in s["badges"]]))


def extend_hv(stocks: list[dict], start5y: str) -> None:
    """HV1 stocks: check whether today's volume is also a 3- or 5-year high."""
    todo = [s for s in stocks if "HV" in s["badges"]]
    if not todo:
        return
    bars = download_bars([s["ticker"] for s in todo], start5y)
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
    s = sma(c, 150)                                   # ~30-week MA
    if len(c) < 175 or np.isnan(s[-21]):
        return None
    slope = s[-1] / s[-21] - 1
    ext = c[-1] / s[-1] - 1
    if c[-1] > s[-1] and slope > 0:
        below = np.where(c < s)[0]
        age = int(len(c) - 1 - below[-1]) if len(below) else len(c)
        sub = "2C" if ext >= 0.50 else ("2A" if age <= 60 and ext < 0.30 else "2B")
        return {"stage": sub, "ext": round(ext * 100, 1), "age": age}
    older = s[-61] if not np.isnan(s[-61]) else s[-21]
    if c[-1] < s[-1] and slope < 0:
        st = "4"
    elif s[-1] < older:
        st = "1"
    else:
        st = "3"
    return {"stage": st, "ext": round(ext * 100, 1), "age": None}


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


# --------------------------------------------------------------------------
# Technical pass (price/volume only)
# --------------------------------------------------------------------------
def technical_pass(bars: dict[str, pd.DataFrame], names: dict[str, str], cfg=CFG):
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
            "rsRaw": 0.4 * ret(c, 63) + 0.2 * ret(c, 126) + 0.2 * ret(c, 189) + 0.2 * ret(c, 252),
            "atrRatio": atr(h, l, c, 5) / max(atr(h, l, c, 20), 1e-9),
        })
    if not rows:
        return [], 0, None
    df = pd.DataFrame(rows)
    df["rs"] = pct_rank(df["rsRaw"])
    df["mom"] = pd.concat([pct_rank(df["r1"]), pct_rank(df["r3"]), pct_rank(df["r6"])], axis=1).max(axis=1)
    df["p1d"], df["p1w"], df["p1m"] = pct_rank(df["r1d"]), pct_rank(df["r1w"]), pct_rank(df["r1"])
    as_of = str(pd.Timestamp(df["date"].max()).date())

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

        db = detect_db(h, l, c, v, cfg)
        if db:
            b["DB"] = db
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
        if min(r["p1d"], r["p1w"], r["p1m"]) >= cfg["c97_pct"]:
            b["97C"] = {"state": "hit", "p1d": int(r["p1d"]), "p1w": int(r["p1w"]), "p1m": int(r["p1m"])}
        hi_idx = int(np.argmax(h[-252:]))
        days_since_high = min(252, len(h)) - 1 - hi_idx
        if days_since_high < cfg["w52_days"]:
            b["52W"] = {"state": "hit", "daysAgo": int(days_since_high), "high": round(hi52, 2)}
        if v[-1] >= v[-252:].max():
            b["HV"] = {"state": "hit", "years": 1, "volM": round(v[-1] / 1e6, 1)}

        on_cand = c[-1] >= hi52 * (1 - cfg["on_from_high"]) and rs >= cfg["on_min_rs"] and c[-1] > s50[-1]
        tml_cand = r["dv20"] >= cfg["tml_dollar_vol"] and rs >= cfg["tml_min_rs"] and c[-1] > s50[-1]
        if not b and not on_cand and not tml_cand:
            continue

        pivot = (b.get("KQ", {}).get("pivot") or b.get("DB", {}).get("boxTop")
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
            "sector": None, "industry": None, "sectorEtf": None, "marketCap": None, "erDays": None,
            "badges": b, "_on": on_cand, "_tml": tml_cand,
            "spark": [round(float(x), 2) for x in c[-60:]],
        })
    return out, len(df), as_of


def apply_info(cands: list[dict], info: dict[str, dict], as_of: str, etf_chg: dict, cfg=CFG):
    asof_d = dt.date.fromisoformat(as_of)
    keep = []
    for s in cands:
        i = info.get(s["ticker"]) or {}
        mc = i.get("marketCap")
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
        eps, sales = i.get("epsGrowth"), i.get("salesGrowth")
        if s["_on"] and eps is not None and sales is not None \
                and eps >= cfg["on_eps_growth"] and sales >= cfg["on_sales_growth"]:
            s["badges"]["ON"] = {"state": "hit", "epsGrowth": round(eps * 100), "salesGrowth": round(sales * 100)}
        if s["_tml"] and sales is not None and sales >= cfg["tml_sales_growth"]:
            s["badges"]["TML"] = {"state": "hit", "salesGrowth": round(sales * 100), "dollarVol": s["dollarVol"]}
        if s["badges"]:
            keep.append(s)
    return keep


def cap_per_scan(stocks: list[dict], cfg=CFG) -> list[dict]:
    chosen = set()
    for code, _ in SCANS:
        members = sorted((s for s in stocks if code in s["badges"]), key=lambda s: (-s["score"], -s["rs"]))
        chosen.update(s["ticker"] for s in members[: cfg["per_scan_max"]])
    out = [s for s in stocks if s["ticker"] in chosen]
    for s in out:
        s.pop("_on", None)
        s.pop("_tml", None)
    return sorted(out, key=lambda s: (-s["score"], -s["rs"]))


def etf_changes(bars: dict[str, pd.DataFrame]) -> dict[str, float]:
    out = {}
    for sym in list(SECTOR_ETF.values()) + ["SPY"]:
        df = bars.get(sym)
        if df is not None and len(df) > 1:
            c = df["Close"].to_numpy(float)
            out[sym] = round((c[-1] / c[-2] - 1) * 100, 2)
    return out


def write_output(stocks, universe_n, scanned_n, as_of, etf_chg, demo=False, cfg=CFG) -> Path:
    counts = {code: sum(code in s["badges"] for s in stocks) for code, _ in SCANS}
    payload = {
        "version": 2,
        "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "asOf": as_of, "demo": demo, "universe": universe_n, "scanned": scanned_n,
        "count": len(stocks), "sectorEtfs": etf_chg,
        "scans": [{"code": c, "name": n, "count": counts[c]} for c, n in SCANS],
        "config": cfg, "stocks": stocks,
    }
    hist = DATA / "history"
    hist.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, separators=(",", ":"))
    (DATA / "latest.json").write_text(text)
    (hist / f"{as_of}.json").write_text(text)
    files = sorted(hist.glob("*.json"), reverse=True)
    for old in files[cfg["history_keep"]:]:
        old.unlink()
    dates = [p.stem for p in files[: cfg["history_keep"]]]
    (DATA / "index.json").write_text(json.dumps({"dates": dates}))
    return DATA / "latest.json"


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

    for sym in list(SECTOR_ETF.values()) + ["SPY"]:
        bars[sym] = frame(100 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, n))), np.full(n, 5e6))
    return bars, names


def run_demo() -> None:
    rng = np.random.default_rng(3)
    bars, names = make_demo_bars()
    etf_chg = etf_changes(bars)
    for sym in etf_chg:
        bars.pop(sym, None)
    cands, scanned, as_of = technical_pass(bars, names)
    sectors = [(s, i) for s, i in [
        ("Technology", "Software - Infrastructure"), ("Technology", "Semiconductors"),
        ("Healthcare", "Diagnostics & Research"), ("Industrials", "Aerospace & Defense"),
        ("Consumer Cyclical", "Internet Retail"), ("Energy", "Oil & Gas Midstream"),
        ("Financial Services", "Capital Markets")]]
    info = {}
    for k, s in enumerate(cands):
        sec, ind = sectors[k % len(sectors)]
        ts = (dt.datetime(2026, 12, 11, tzinfo=dt.timezone.utc) + dt.timedelta(days=int(rng.integers(1, 40)))).timestamp()
        info[s["ticker"]] = {"marketCap": float(rng.uniform(1.2e9, 3e11)), "sector": sec, "industry": ind,
                             "epsGrowth": float(rng.uniform(-0.2, 0.9)), "salesGrowth": float(rng.uniform(-0.05, 0.6)),
                             "earningsTs": [ts]}
    stocks = cap_per_scan(apply_info(cands, info, as_of, etf_chg))
    for s in stocks:
        if s["ticker"].startswith("BG"):
            s["ticker"] = "DM" + s["ticker"][2:]
            s["name"] = "Demo Stock " + s["ticker"][2:]
        if "PEG" in s["badges"]:
            s["badges"]["PEG"]["earnings"] = True
        if "HV" in s["badges"]:
            s["badges"]["HV"]["years"] = int(rng.choice([1, 3, 5]))
    path = write_output(stocks, len(bars), scanned, as_of, etf_chg, demo=True)
    print(f"demo: {len(stocks)} stocks -> {path}")
    print({c: sum(c in s["badges"] for s in stocks) for c, _ in SCANS})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    if args.demo:
        return run_demo()

    t0 = time.time()
    names = load_universe()
    tickers = sorted(names)[: args.limit] if args.limit else sorted(names)
    print(f"universe: {len(tickers)} symbols")
    start = (dt.date.today() - dt.timedelta(days=CFG["history_days"])).isoformat()
    etfs = list(SECTOR_ETF.values()) + ["SPY"]
    bars = download_bars(tickers + etfs, start)
    etf_chg = etf_changes(bars)
    for sym in etfs:
        if sym not in names:
            bars.pop(sym, None)
    print(f"bars for {len(bars)} symbols ({time.time() - t0:.0f}s)")

    cands, scanned, as_of = technical_pass(bars, names)
    if not cands:
        sys.exit("No candidates. Check the data download.")
    print(f"{scanned} liquid stocks, {len(cands)} candidates as of {as_of}; fetching profiles...")
    info = fetch_info([s["ticker"] for s in cands])
    stocks = cap_per_scan(apply_info(cands, info, as_of, etf_chg))
    print(f"{len(stocks)} stocks after market-cap filter ({time.time() - t0:.0f}s)")
    verify_earnings(stocks)
    extend_hv(stocks, (dt.date.today() - dt.timedelta(days=int(365.25 * 5) + 20)).isoformat())
    path = write_output(stocks, len(tickers), scanned, as_of, etf_chg)
    print(f"wrote {path} in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
