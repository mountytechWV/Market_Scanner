# MT Setup Scanner

A nightly multi-scan watchlist builder published as a GitHub Pages site. Each scan is a swipeable column (plus a "Top Watchlist" column of the 25 best scores), and every stock is tagged with every other scan it passes. Universe: US stocks and ADRs over $5, $10M+/day traded, $1B+ market cap.

| Badge | Scan |
|---|---|
| **KQ** | Qullamaggie flag: 30%+ run, tight base near highs riding the 10/20 EMAs, top 10% momentum, ADR 3.5%+. Filled = broke out today |
| **MM** | Minervini Trend Template (price > 50 > 150 > 200 SMA, rising 200, 30%+ off the low, within 25% of the high, RS 70+) |
| **ON** | O'Neil: within 15% of the high, RS 80+, latest quarter EPS growth 25%+ and sales growth 20%+ |
| **DB** | Darvas box near 52-week highs. Filled = breakout in the last 3 days on 1.5x volume, outlined = within 3% of the box top |
| **PEG** | Power Earnings Gap: 10%+ gap on 3x volume, still above the gap-day low. Dashed = earnings unconfirmed, GAP = non-earnings gap |
| **SB4** | Stockbee 4% gainer on higher volume than the prior day |
| **SBW** | Stockbee 20%+ gain over 5 days |
| **SB9** | Stockbee 9M+ shares traded on an up day |
| **97C** | 97 Club: top 3% of the universe on day, week and month returns |
| **TML** | Liquid growth: $100M+/day traded, sales growth 25%+, RS 70+ |
| **52W** | New 52-week high in the last 5 sessions |
| **HV1/3/5** | Highest volume in 1, 3 or 5 years |

Also shown: **ER-n** (earnings in n calendar days), **Weinstein stage** (1, 2A early, 2B mature, 2C extended, 3, 4 vs. the 30-week MA), the **sector ETF** colored by its daily move, **RS rank** (square) and **Setup score** (circle: RS, distance to pivot in ADRs, volatility contraction).

TML, 97C, the stage sub-letters and the Setup score are my interpretations; Steve hasn't published his formulas.

## How it works

1. A GitHub Action (`.github/workflows/scan.yml`) runs every weekday evening at 8:30pm ET (9:30pm during daylight saving time; see the comment in the workflow to adjust).
2. `scanner/scan.py` pulls the US stock list from Nasdaq Trader and daily bars from Yahoo Finance (no API keys), filters to stocks over $5 with $20M+ average daily dollar volume, and runs all the scans, then looks up market cap, sector, fundamentals and earnings dates for the candidates.
3. Results are committed to `data/` (`latest.json`, one file per day in `data/history/`, and `index.json`).
4. `index.html` reads those files. Old scans stay in the repo, so the date picker lets you look back.

Nothing is stored in the browser.

## Setup

1. Create a new repo (for example `mountytechWV/mt-setup-scanner`) and upload everything in this folder, including the hidden `.github` folder.
2. **Settings → Actions → General → Workflow permissions:** choose *Read and write permissions*.
3. **Settings → Pages:** Source = *Deploy from a branch*, branch `main`, folder `/ (root)`.
4. **Actions → Nightly setup scan → Run workflow** to do the first scan now. It takes roughly 15-30 minutes.
5. Open `https://mountytechwv.github.io/mt-setup-scanner/`.

The `data/` folder ships with made-up demo tickers so the page works immediately. The first real run replaces it. You can delete `data/history/2026-12-11.json` afterward.

## Tuning

All thresholds live in the `CFG` block at the top of `scanner/scan.py` (min price, liquidity, ADR, base depth, gap size, volume multiples, etc.).

Run locally:

```bash
pip install -r scanner/requirements.txt
python scanner/scan.py --limit 300     # quick test
python scanner/scan.py                 # full scan
python scanner/scan.py --demo          # synthetic demo data, no network
python -m http.server                  # then open http://localhost:8000
```

## Notes

- Yahoo Finance via `yfinance` is free but unofficial. If it ever starts failing, the download function is the only piece that needs to change (Webull OpenAPI, Massive or FMP can drop in).
- If the workflow runs on a market holiday, it just rewrites the previous day's file.
- GitHub may delay scheduled runs by a few minutes, and it pauses schedules in repos with no activity for 60 days. The nightly commits keep it active.
- Not financial advice.
