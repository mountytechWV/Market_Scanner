# MT Setup Scanner (PC version, Schwab data)

A nightly multi-scan swing watchlist that runs on your Windows PC. Price and volume come from your Schwab account. Each scan is a swipeable column, and every stock is tagged with every other scan it passes. Results open in your browser from a file on your PC, so there is no website and no server.

## Keeping your keys safe

| What | Where it lives | Who can read it |
|---|---|---|
| Schwab App Key, App Secret, callback URL | Windows Credential Manager, under "MT Setup Scanner" | Only your Windows login |
| Schwab login token (refreshes itself, lasts 7 days) | `%LOCALAPPDATA%\MTSetupScanner\schwab_token.json` | Only your Windows login |
| Scan results | `data\` in this folder | Anyone using this folder (no secrets in it) |

- The keys are typed into a hidden prompt during setup. They are never written into this folder, the page, the logs or the code, so you can share or zip this folder safely.
- **Give your Schwab app only the "Market Data Production" API product.** Leave "Accounts and Trading Production" off. Then even a leaked key can read quotes but can't see your account or place trades.
- Never paste your App Key or Secret into a chat, an AI assistant, an email or a file.
- `Remove Keys.bat` deletes the stored keys and login from this PC. You can also revoke the app any time on developer.schwab.com.

## One-time setup

### 1. Create a Schwab developer app
1. Sign in at **developer.schwab.com** with your Schwab login and request access to the **Trader API – Individual**.
2. Under **Dashboard → Apps → Create App**:
   - API Product: **Market Data Production** only
   - Callback URL: `https://127.0.0.1:8182`
3. Wait until the app's status shows **Ready For Use**. Approval can take a few days.
4. Keep that page open. You'll need the **App Key** and **Secret** in step 3.

### 2. Install Python
Install Python 3.10 or newer from python.org. During install, tick **"Add python.exe to PATH"**.

### 3. Run Setup
1. Unzip this folder somewhere permanent, for example `C:\MT_Setup_Scanner`.
2. Double-click **`Setup.bat`**. It will:
   - create a private Python environment inside the folder and install the packages
   - ask for your App Key and Secret (typing is hidden) and store them in Windows Credential Manager
   - open Schwab in your browser so you can log in and approve. Your browser may warn about the certificate on `127.0.0.1`. That page is the scanner on your own PC catching the login, so it's safe to continue.
   - schedule the scan for weeknights at 8:30 PM
   - offer to run the first scan (about 20-30 minutes)

## Everyday use

| File | What it does |
|---|---|
| `Open Scanner.bat` | Opens the results page |
| `Run Scan Now.bat` | Runs a scan right away |
| `Relogin Schwab.bat` | Logs in to Schwab again. **Needed once a week.** Schwab ends API logins after 7 days |
| `Remove Keys.bat` | Deletes your stored keys and login from this PC |

The page shows a yellow banner when the Schwab login has 2 days or less left, and a red banner if the last scan failed. Scan logs are in `logs\scan.log`.

**Scheduling notes:** the task runs when you're logged in to Windows. If the PC is asleep at 8:30 it will try to wake it. If the PC was off, the scan runs as soon as you log in. You can change the time in Windows Task Scheduler (task name: MT Setup Scanner).

## Where the data comes from
- **Stock list:** Nasdaq Trader's daily symbol files
- **Price and volume bars:** your Schwab account (about 2,000-3,000 liquid stocks; one quote pass first filters out illiquid names, and calls are paced under Schwab's 120 per minute limit)
- **Sector, industry, market cap, EPS and sales growth, earnings dates:** Yahoo Finance (no key). Schwab doesn't provide these. If Yahoo is unavailable, those badges just come up blank and the rest of the scan still works.

## Scans and badges

| Badge | Scan |
|---|---|
| **KQ** | Qullamaggie flag: 30%+ run, tight base near highs riding the 10/20 EMAs, top 10% momentum, ADR 3.5%+. Filled = broke out today |
| **MM** | Minervini Trend Template |
| **ON** | O'Neil: within 15% of high, RS 80+, quarterly EPS growth 25%+ and sales growth 20%+ |
| **DB** | Darvas box near 52-week highs. Filled = breakout in the last 3 days on 1.5x volume, outlined = within 3% of the box top |
| **PEG** | Power Earnings Gap: 10%+ gap on 3x volume, still above the gap-day low (dashed = earnings unconfirmed, GAP = non-earnings gap) |
| **SB4 / SBW / SB9** | Stockbee: 4% gainer on higher volume / 20%+ in 5 days / 9M+ shares on an up day |
| **97C** | Top 3% of the universe on day, week and month returns |
| **TML** | Liquid growth: $100M+/day, sales growth 25%+, RS 70+ |
| **52W** | New 52-week high in the last 5 sessions |
| **EP** | Qullamaggie Episodic Pivot: 10%+ gap on 3x volume in the last 5 days, still holding |
| **PS** | Qullamaggie Parabolic Short: 50%+ run, 3+ up days, 20%+ above the 10 EMA (filled = first red day) |
| **VCP** | Minervini Volatility Contraction Pattern (shrinking pullbacks, volume drying up) |
| **PP** | Minervini Power Play: 100%+ in ~8 weeks, then a flag 25% or less |
| **CwH** | O'Neil Cup with Handle |
| **FB** | O'Neil Flat Base |
| **WP / EC / B&B / RE / SNORT / EXT / EXH / WD** | Oliver Kell Cycle of Price Action phases |

| **RSNH** | RS line (price ÷ SPY) at a 52-week high; filled = leading price (price still 3%+ below its high) |
| **Rising RS** | RS rank up 15+ points in 4 weeks to 70+ (the ▲/▼ next to the RS square is the 4-week change) |
| **HOLD** | Strong on down days: gave up 25% or less of SPY's drop on its 0.5%+ down days over the last 25 sessions |

Each scan marks stocks **NEW** since the previous scan and lists what dropped off. Short-side rows show short interest (% of float) and days to cover. The Watchlist and Scans tabs show a caution banner when QQQ is in a correction, a rally attempt, or an uptrend under pressure.

The app has four tabs: Watchlist, Scans (sidebar grouped by trader, plus Short ideas), Groups (Sector → Theme → Industry) and Market (O'Neil Market Pulse with Follow-Through Days and distribution days, plus index and sector ETF stages). Chart patterns are computer approximations; always check the chart.
| **HV1/3/5** | Highest volume in 1, 3 or 5 years |
| **ER-n** | Earnings in n calendar days |
| **1 / 2A / 2B / 2C / 3 / 4** | Weinstein stage vs. the 30-week MA |

Square = RS rank (1-99). Circle = Setup score (1-99: RS, closeness to pivot in ADRs, volatility tightening). Universe: $5+, $10M+/day, $1B+ market cap. All thresholds are in the `CFG` block at the top of `scanner\scan.py`.

The `data\` folder ships with made-up demo tickers so the page works before your first scan.

## Optional: GitHub version
The `.github` folder still holds a GitHub Actions workflow that runs the same scanner with free Yahoo data (`--provider yahoo`) and serves the page on GitHub Pages. It never uses your Schwab keys. Ignore it if you're running on your PC only.

Not financial advice.
