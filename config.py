"""
All tunable parameters for the ORB day trading system live here.
Nothing else in the codebase should hardcode strategy parameters —
this is the single place to tune and re-run backtests from.
"""

# --- Watchlist ---------------------------------------------------------
# Keep this to liquid, high-average-volume names/ETFs. Illiquid stocks blow
# up slippage assumptions and make the backtest lie to you.
#
# Nasdaq-100 constituents as of Sep 2026 (includes both GOOG and GOOGL share
# classes, which is normal for this index). live_bot.py fetches bars for all
# candidate symbols in a single batched API call each poll (get_recent_bars_bulk),
# so a list this size doesn't multiply API requests per symbol the way the old
# per-symbol fetch would have.
WATCHLIST = [
    "ADBE", "AMD", "ABNB", "ALNY", "GOOGL", "GOOG", "AMZN", "AEP", "AMGN", "ADI",
    "AAPL", "AMAT", "APP", "ARM", "ASML", "ALAB", "ADSK", "ADP", "AXON", "BKR",
    "BKNG", "AVGO", "CDNS", "CTAS", "CSCO", "CCEP", "CMCSA", "CEG", "CPRT", "CRWV",
    "COST", "CRWD", "CSX", "DDOG", "DXCM", "FANG", "DASH", "EA", "EXC", "FAST",
    "FER", "FTNT", "GEHC", "GILD", "HON", "IDXX", "INTC", "INTU", "ISRG", "KDP",
    "KLAC", "KHC", "LRCX", "LIN", "LITE", "MAR", "MRVL", "MELI", "META", "MCHP",
    "MU", "MSFT", "MSTR", "MDLZ", "MPWR", "MNST", "NBIS", "NFLX", "NVDA", "NXPI",
    "ORLY", "ODFL", "PCAR", "PLTR", "PANW", "PAYX", "PYPL", "PDD", "PEP", "QCOM",
    "REGN", "RKLB", "ROP", "ROST", "SNDK", "STX", "SHOP", "SBUX", "SNPS", "TMUS",
    "TTWO", "TER", "TSLA", "TXN", "TRI", "VRTX", "WMT", "WBD", "WDC", "WDAY", "XEL",
]

# --- Strategy switch --------------------------------------------------------
# Turns new ORB entries on/off. Open positions are still managed and flattened.
ORB_ENABLED = True

# --- Opening range -------------------------------------------------------
OPENING_RANGE_MINUTES = 15          # length of the opening range (9:30-9:45 ET default)
MIN_OR_RANGE_PCT = 0.001            # skip symbols whose OR is < 0.1% of price (too tight/noisy)
MAX_OR_RANGE_PCT = 0.04             # skip symbols whose OR is > 4% of price (already exhausted the move)

# --- Entry ---------------------------------------------------------------
VOLUME_CONFIRMATION_MULT = 1.5      # breakout bar volume must be >= 1.5x the avg opening-range bar volume
ALLOW_SHORTS = False                # short breakdowns below OR low; requires shortable/marginable symbols
ENTRY_CUTOFF_TIME = "15:00"         # ET — no new entries after this time
BREAKOUT_BUFFER_PCT = 0.0005        # require price to clear the OR high/low by this % to avoid false breaks

# --- Risk management -------------------------------------------------------
RISK_PCT_PER_TRADE = 0.01           # risk 1% of account equity per trade (sized off stop distance)
REWARD_RISK_MULTIPLE = 2.0          # take-profit distance = this many multiples of the stop distance
MAX_TRADES_PER_DAY = 6              # circuit breaker: stop opening new trades after N trades in a day
MAX_DAILY_LOSS_PCT = 0.03           # circuit breaker: stop trading for the day after losing this % of equity
MAX_CONCURRENT_POSITIONS = 6        # don't hold more than N open positions at once
ONE_TRADE_PER_SYMBOL_PER_DAY = True # don't re-enter a symbol after it's been stopped out/closed today

# Hard cap on total NOTIONAL capital deployed across all trades in a single day
# (sum of entry_price * shares at the moment each position is opened), regardless
# of what the risk-per-trade math alone would size a position at. This is a
# separate control from RISK_PCT_PER_TRADE: risk sizing limits how much you can
# LOSE per trade based on stop distance; this limits how much capital gets
# deployed/exposed in the first place. A trade that would exceed the remaining
# daily budget is sized down to fit it (or skipped if the budget is exhausted).
MAX_NOTIONAL_PER_TRADE = 100_000        # never deploy more than $100k notional in a single trade
MAX_DAILY_NOTIONAL_TRADED = 1_000_000   # e.g. 1_000_000 = never deploy more than $1M/day total

# --- Breakeven stop ---------------------------------------------------------
# Once an open position has moved this many multiples of its initial risk
# (the entry-to-stop distance) in our favor, move that position's stop-loss
# order up to breakeven (the entry price). This does NOT touch the
# take-profit target or cap the upside in any way — the trade is still free
# to run all the way to target. All it does is guarantee that a winner which
# gives back its gains exits flat instead of round-tripping into a full
# stop-loss loss. Set to None to disable this behavior entirely.
BREAKEVEN_TRIGGER_R = 1.0

# --- Closing-time take-profit tightening -------------------------------------
# Starting this many minutes before FLATTEN_TIME, progressively pull each open
# position's take-profit limit down toward the live price instead of leaving it
# sitting at its original target. A position that popped earlier in the day but
# has since faded back toward (or through) breakeven would otherwise just ride
# that fade all the way to the 15:45 flatten instead of locking in whatever's
# left. This interpolates linearly from the original target to the live price
# over the window, so by the moment flatten fires the limit is effectively
# "sell here" rather than "sell at a target that's no longer realistic today".
# It never loosens (only ratchets toward the live price) and never touches the
# stop-loss leg — apply_breakeven_stops() already covers downside protection.
# Set to None/0 to disable this behavior entirely.
TIGHTEN_BEFORE_CLOSE_MINUTES = 60
# Minimum seconds between limit-order replace calls for the same symbol during
# the tightening window, so this doesn't hit Alpaca's replace-order API on
# every single 15s poll — a periodic ratchet is plenty for this purpose.
TIGHTEN_STEP_SECONDS = 300

# --- AI trade filter (ai_filter.py) -------------------------------------------
# Before each breakout order is sent, Claude reviews the signal (volume quality,
# nearby prior-day levels, extension from VWAP, market backdrop, stop width) and
# either CONFIRMs or VETOes it. It can also shrink the position and shorten or
# extend the take-profit within 1R-3R. It can never widen the stop or enlarge a
# position. If the API is unavailable, trades go ahead as plain ORB.
#   "enforce" - the AI's decision is applied (default)
#   "shadow"  - the AI's decision is only logged; trades go ahead as plain ORB
#   "off"     - the filter is not called at all
AI_FILTER_MODE = "enforce"
AI_MIN_CONFIDENCE = 0.55     # a CONFIRM below this confidence is treated as a VETO
AI_MAX_STOP_PCT = 0.03       # hard limit: never take a trade whose stop is > 3% from entry

# --- Intraday momentum on QQQ (momentum_strategy.py) ---------------------------
# Second strategy, run alongside ORB: the "noise area" breakout from Zarattini,
# Aziz & Barbon (2024). Backtested on QQQ 2016-2026 (research_spy_momentum.py):
# Sharpe ~1.1 after the paper was published, robust to doubled trading costs.
# Checks every 30 min from 10:00 to 15:30 ET; long above the noise band, short
# below it, trailing stop at the band/VWAP, flat by the close. Sized to a target
# daily volatility, capped at a max leverage. Started at HALF the published size
# (1% vol target, 2x cap vs 2% / 4x) until live results match the backtest.
MOMENTUM_ENABLED = True
MOMENTUM_SYMBOL = "QQQ"
MOMENTUM_TARGET_VOL = 0.01
MOMENTUM_MAX_LEVERAGE = 2.0
MOMENTUM_ALLOW_SHORTS = True
# Close only once the exit line has been crossed at this many 30-minute checks
# in a row (1 = the published rule). 2 was better in every test in
# research_momentum_timing.py (Sharpe 1.19 -> 1.37, max drawdown 20% -> 15%).
MOMENTUM_EXIT_CONFIRM_CHECKS = 2

# --- Time stop -------------------------------------------------------------
FLATTEN_TIME = "15:45"              # ET — close everything by this time, no exceptions
MARKET_CLOSE_TIME = "16:00"

# --- Execution / paper trading ----------------------------------------------
ORDER_TYPE = "market"               # entry order type placed once breakout confirms
USE_BRACKET_ORDERS = True           # attach stop-loss + take-profit as a bracket at entry time
POLL_INTERVAL_SECONDS = 15          # how often the live bot checks for breakouts during the OR-complete window
DATA_FEED = "iex"                   # "iex" works on free/paper accounts; use "sip" if you have that data plan

# --- Backtest defaults -------------------------------------------------------
BACKTEST_DEFAULT_DAYS = 60
BACKTEST_SLIPPAGE_PCT = 0.0005      # assumed slippage per fill (0.05%) — deliberately pessimistic
BACKTEST_COMMISSION_PER_TRADE = 0.0 # Alpaca is commission-free; kept for realism if you port this elsewhere

# --- Account / API -----------------------------------------------------------
PAPER_TRADING = True                # this codebase is paper-only; live_bot.py refuses to run if False

# --- Push notifications (ntfy.sh) --------------------------------------------
# Free, no-account push notifications to your phone. Install the "ntfy" app
# (iOS App Store / Google Play), open it, tap "+", and subscribe to the exact
# topic name below (case-sensitive) — that's the entire setup. Topic names
# on ntfy.sh act like an unlisted channel: anyone who knows the exact string
# could subscribe too, so this one was randomly generated to keep it private.
# Change it any time in this file (then re-subscribe in the app to the new name).
NTFY_ENABLED = True
NTFY_TOPIC = "pob-orb-vkfmwlc1yr"

# --- Runtime overrides (settings.json) ---------------------------------------
# Optional runtime overrides for the parameters above, written by the
# dashboard's Settings panel (the gear icon in dashboard.py) and committed to
# the repo as settings.json by a small PHP proxy. This lets these parameters
# be tuned from the dashboard, from any browser, without editing this file or
# asking Claude to make a code change — the next thing that imports this
# module (live_bot.py, strategy.py, a manual backtest run) picks up whatever
# is currently committed to settings.json.
#
# ORDER_TYPE and USE_BRACKET_ORDERS are intentionally left out of the
# override list below: neither is actually read anywhere in live_bot.py —
# entries are always market orders wrapped in a bracket order — so exposing
# them as "changeable" would silently do nothing. PAPER_TRADING is also never
# overridable this way; it's a hardcoded safety rail, not a tunable.
import json as _json
import os as _os

SETTINGS_FILE = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "settings.json")

_OVERRIDABLE_KEYS = {
    "WATCHLIST", "OPENING_RANGE_MINUTES", "MIN_OR_RANGE_PCT", "MAX_OR_RANGE_PCT",
    "VOLUME_CONFIRMATION_MULT", "ALLOW_SHORTS", "ENTRY_CUTOFF_TIME", "BREAKOUT_BUFFER_PCT",
    "RISK_PCT_PER_TRADE", "REWARD_RISK_MULTIPLE", "MAX_TRADES_PER_DAY", "MAX_DAILY_LOSS_PCT",
    "MAX_CONCURRENT_POSITIONS", "ONE_TRADE_PER_SYMBOL_PER_DAY", "MAX_NOTIONAL_PER_TRADE",
    "MAX_DAILY_NOTIONAL_TRADED", "BREAKEVEN_TRIGGER_R", "TIGHTEN_BEFORE_CLOSE_MINUTES",
    "TIGHTEN_STEP_SECONDS", "FLATTEN_TIME", "MARKET_CLOSE_TIME",
    "POLL_INTERVAL_SECONDS", "DATA_FEED", "BACKTEST_DEFAULT_DAYS", "BACKTEST_SLIPPAGE_PCT",
    "BACKTEST_COMMISSION_PER_TRADE", "NTFY_ENABLED", "NTFY_TOPIC",
    "AI_FILTER_MODE", "AI_MIN_CONFIDENCE", "AI_MAX_STOP_PCT",
    "MOMENTUM_ENABLED", "MOMENTUM_SYMBOL", "MOMENTUM_TARGET_VOL", "MOMENTUM_MAX_LEVERAGE",
    "MOMENTUM_ALLOW_SHORTS", "MOMENTUM_EXIT_CONFIRM_CHECKS", "ORB_ENABLED",
}


def apply_settings_overrides(path=None):
    """Load settings.json (if present) and override the module-level values
    above for any recognized key. Safe to call more than once. A missing
    file, unreadable/malformed JSON, or an unrecognized key are all ignored
    (and logged) rather than raised, so a bad settings.json can never take
    live trading down — it just falls back to the defaults in this file."""
    path = path or SETTINGS_FILE
    if not _os.path.exists(path):
        return {}
    try:
        with open(path) as f:
            overrides = _json.load(f)
    except Exception as exc:
        print(f"config: could not read {path} ({exc}); using in-file defaults.")
        return {}
    applied = {}
    for key, value in overrides.items():
        if key not in _OVERRIDABLE_KEYS:
            print(f"config: ignoring unrecognized settings.json key {key!r}.")
            continue
        globals()[key] = value
        applied[key] = value
    return applied


apply_settings_overrides()
