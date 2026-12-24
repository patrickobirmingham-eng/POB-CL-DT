"""
Generates a static HTML dashboard (docs/index.html) summarizing the paper
trading account: current equity, an equity curve, open positions, and recent
order history. Meant to be run as a step in the GitHub Actions workflow after
each bot session, with the output committed and served via GitHub Pages.

This is read-only — it never places or modifies orders.
"""
import csv
import json
import math
import os
from collections import defaultdict, deque
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

from alpaca.trading.client import TradingClient
from alpaca.trading.requests import GetOrdersRequest
from alpaca.trading.enums import QueryOrderStatus
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockSnapshotRequest

import config as bot_config
import momentum_panel

ET = ZoneInfo("America/New_York")
OUTPUT_DIR = "docs"
OUTPUT_FILE = os.path.join(OUTPUT_DIR, "index.html")

# Optional "Refresh" button on the dashboard: pulls live account/positions/
# orders on demand via a small read-only PHP proxy (holds the Alpaca keys
# server-side, e.g. hosted on Bluehost) rather than only showing the snapshot
# from whenever the bot last pushed. Both come from GitHub Actions repo
# variables (Settings -> Secrets and variables -> Actions -> Variables) —
# not secrets, since the token ends up embedded in this public page anyway;
# it only deters casual random hits, it's not a real access boundary. Leave
# DASHBOARD_REFRESH_URL unset to hide the button entirely (default today).
REFRESH_ENDPOINT = os.getenv("DASHBOARD_REFRESH_URL", "")
REFRESH_TOKEN = os.getenv("DASHBOARD_REFRESH_TOKEN", "")

# Settings panel (gear icon): lets you change the tunable parameters in
# config.py from the dashboard, in any browser, and have them saved to
# settings.json in the repo — not to this browser's local storage — so
# every browser sees the same values and live_bot.py/strategy.py pick them
# up on their next run (config.py applies settings.json overrides at import
# time). Reading the current values is done straight from the public repo
# (no proxy needed); saving requires a passcode you type each time, checked
# server-side by a small PHP proxy that commits settings.json via the GitHub
# API — the passcode is never embedded in this page, unlike REFRESH_TOKEN
# above, because this one can change live trading parameters, not just read
# data. Leave DASHBOARD_SETTINGS_SAVE_URL unset to hide the gear icon.
SETTINGS_SAVE_ENDPOINT = os.getenv("DASHBOARD_SETTINGS_SAVE_URL", "")

# Trading stats (Realized P&L, Win Rate, Closed Trades, Closed Orders, Income by
# Day, the daily P&L chart) count trades closed on or after this date. The
# first day, 2026-09-22, sized every trade off the whole account by mistake
# (6 trades, +$13,336), which skewed the totals; the owner asked to start the
# record on 2026-09-23. Account values (Equity, Cash...) are Alpaca's real
# balances and still include that day.
STATS_START_DATE = "2026-09-23"
SETTINGS_SOURCE_URL = (
    "https://raw.githubusercontent.com/patrickobirmingham-eng/POB-CL-DT/main/settings.json"
)

# Ordered, grouped list of the config.py parameters exposed in the Settings
# panel. Deliberately excludes PAPER_TRADING (a hardcoded safety rail, never
# meant to be a runtime toggle) and ORDER_TYPE / USE_BRACKET_ORDERS (neither
# is actually read anywhere in live_bot.py, so exposing them as "changeable"
# would silently do nothing).
SETTINGS_FIELDS = [
    {"key": "ORB_ENABLED", "label": "ORB strategy on (new entries)", "group": "Entry & Opening Range", "type": "bool",
     "tooltip": "Turns new opening-range-breakout trades on or off. Open positions are still managed and closed by the flatten time; the QQQ momentum strategy is unaffected."},
    {"key": "OPENING_RANGE_MINUTES", "label": "Opening range length", "group": "Entry & Opening Range", "type": "number", "step": 1, "min": 1, "suffix": "min",
     "tooltip": "Length of the opening-range window used to compute breakout levels (e.g. 15 = the first 15 minutes after the open, 9:30–9:45 ET)."},
    {"key": "MIN_OR_RANGE_PCT", "label": "Min opening-range size", "group": "Entry & Opening Range", "type": "percent", "step": 0.01,
     "tooltip": "Skip a symbol for the day if its opening range is smaller than this % of price — a range this tight is usually noise, not a real range."},
    {"key": "MAX_OR_RANGE_PCT", "label": "Max opening-range size", "group": "Entry & Opening Range", "type": "percent", "step": 0.01,
     "tooltip": "Skip a symbol for the day if its opening range is larger than this % of price — a range this wide usually means the move already happened."},
    {"key": "VOLUME_CONFIRMATION_MULT", "label": "Volume confirmation multiple", "group": "Entry & Opening Range", "type": "number", "step": 0.1, "min": 0, "suffix": "x avg OR volume",
     "tooltip": "The breakout bar's volume must be at least this many times the average opening-range bar volume to count as a valid breakout."},
    {"key": "BREAKOUT_BUFFER_PCT", "label": "Breakout buffer", "group": "Entry & Opening Range", "type": "percent", "step": 0.01,
     "tooltip": "Price must clear the opening-range high/low by this % before a breakout triggers, to filter out marginal false breaks."},
    {"key": "ENTRY_CUTOFF_TIME", "label": "Entry cutoff time (ET)", "group": "Entry & Opening Range", "type": "time",
     "tooltip": "No new trades are opened after this time (ET), even if a valid breakout occurs."},
    {"key": "ALLOW_SHORTS", "label": "Allow short breakdowns", "group": "Entry & Opening Range", "type": "bool",
     "tooltip": "If enabled, the bot will also short breakdowns below the opening-range low, not just long breakouts above the high. Requires your account to support shorting."},

    {"key": "RISK_PCT_PER_TRADE", "label": "Risk per trade", "group": "Risk Management", "type": "percent", "step": 0.1, "hint": "% of account equity, sized off stop distance",
     "tooltip": "The dollar amount risked per trade — sized as this % of account equity — based on the distance from entry to stop-loss."},
    {"key": "REWARD_RISK_MULTIPLE", "label": "Reward:risk multiple", "group": "Risk Management", "type": "number", "step": 0.1, "min": 0.1, "suffix": "x stop distance",
     "tooltip": "Take-profit target distance, expressed as a multiple of the stop-loss distance (e.g. 2 = the target is twice as far away as the stop)."},
    {"key": "MAX_TRADES_PER_DAY", "label": "Max trades per day", "group": "Risk Management", "type": "number", "step": 1, "min": 1,
     "tooltip": "Circuit breaker: the bot stops opening new trades once it has opened this many in a single day."},
    {"key": "MAX_DAILY_LOSS_PCT", "label": "Daily loss circuit breaker", "group": "Risk Management", "type": "percent", "step": 0.1, "hint": "stop trading for the day after losing this % of equity",
     "tooltip": "Circuit breaker: if the account's daily P&L drops below −this % of starting equity, the bot flattens all positions and stops trading for the rest of the day."},
    {"key": "MAX_CONCURRENT_POSITIONS", "label": "Max concurrent positions", "group": "Risk Management", "type": "number", "step": 1, "min": 1,
     "tooltip": "The bot won't open a new position if this many positions are already open at once."},
    {"key": "ONE_TRADE_PER_SYMBOL_PER_DAY", "label": "One trade per symbol per day", "group": "Risk Management", "type": "bool",
     "tooltip": "If enabled, a symbol that's already been traded (entered, stopped out, or closed) today won't be re-entered later the same day."},
    {"key": "MAX_NOTIONAL_PER_TRADE", "label": "Max notional per trade", "group": "Risk Management", "type": "number", "step": 1000, "min": 0, "prefix": "$",
     "tooltip": "Hard cap on the dollar amount (entry price × shares) any single trade can deploy, regardless of what risk-per-trade sizing alone would produce."},
    {"key": "MAX_DAILY_NOTIONAL_TRADED", "label": "Max notional per day", "group": "Risk Management", "type": "number", "step": 1000, "min": 0, "prefix": "$",
     "tooltip": "Hard cap on the total dollar amount deployed across all trades combined in a single day — trades are sized down (or skipped) once this is reached."},

    {"key": "BREAKEVEN_TRIGGER_R", "label": "Breakeven trigger", "group": "Breakeven Stop", "type": "nullable_number", "step": 0.1, "min": 0, "suffix": "x initial risk (R)", "hint": "leave blank to disable moving the stop to breakeven",
     "tooltip": "Once a position has moved this many multiples of its initial risk (R) in your favor, its stop-loss moves up to breakeven (entry price) so a winner can't turn into a full loss. Blank disables this."},

    {"key": "TIGHTEN_BEFORE_CLOSE_MINUTES", "label": "Tighten window before close", "group": "Closing-Time Tightening", "type": "nullable_number", "step": 1, "min": 0, "suffix": "min before flatten", "hint": "leave blank to disable tightening take-profit near the close",
     "tooltip": "Starting this many minutes before the flatten-all time, the take-profit limit on each open position is progressively pulled down toward the live price, so a position that popped earlier but has since faded doesn't ride that fade all the way to the forced close. Blank disables this."},
    {"key": "TIGHTEN_STEP_SECONDS", "label": "Tighten update interval", "group": "Closing-Time Tightening", "type": "number", "step": 15, "min": 15, "suffix": "sec",
     "tooltip": "Minimum time between take-profit limit adjustments for the same symbol during the tighten window — keeps this from replacing the order on every single poll."},

    {"key": "FLATTEN_TIME", "label": "Flatten-all time (ET)", "group": "Time / Session", "type": "time",
     "tooltip": "All open positions are closed by this time (ET), no exceptions — the bot's hard end-of-day exit."},
    {"key": "MARKET_CLOSE_TIME", "label": "Market close time (ET)", "group": "Time / Session", "type": "time",
     "tooltip": "The market's official closing time (ET) — a reference point used elsewhere in the bot, separate from the earlier flatten time above."},
    {"key": "POLL_INTERVAL_SECONDS", "label": "Poll interval", "group": "Time / Session", "type": "number", "step": 1, "min": 1, "suffix": "sec",
     "tooltip": "How often (in seconds) the live bot checks prices for breakouts and manages open positions during the trading session."},
    {"key": "DATA_FEED", "label": "Market data feed", "group": "Time / Session", "type": "select", "options": ["iex", "sip"],
     "tooltip": "Which Alpaca market data feed to use. “iex” works on free/paper accounts; “sip” requires a paid data plan but gives fuller market coverage."},

    {"key": "BACKTEST_DEFAULT_DAYS", "label": "Default backtest window", "group": "Backtest Defaults", "type": "number", "step": 1, "min": 1, "suffix": "days",
     "tooltip": "Default number of trading days to look back over when running a backtest, if you don't specify a window."},
    {"key": "BACKTEST_SLIPPAGE_PCT", "label": "Assumed slippage", "group": "Backtest Defaults", "type": "percent", "step": 0.01,
     "tooltip": "Assumed slippage per fill in a backtest, as a % of price — deliberately pessimistic so backtest results don't overstate real-world performance."},
    {"key": "BACKTEST_COMMISSION_PER_TRADE", "label": "Commission per trade", "group": "Backtest Defaults", "type": "number", "step": 0.01, "min": 0, "prefix": "$",
     "tooltip": "Assumed commission per trade in a backtest. Alpaca is commission-free, so this mainly exists for realism if you ever port the strategy elsewhere."},

    {"key": "NTFY_ENABLED", "label": "Push notifications enabled", "group": "Notifications", "type": "bool",
     "tooltip": "Turns push notifications to your phone (via the ntfy.sh app) on or off."},
    {"key": "NTFY_TOPIC", "label": "ntfy.sh topic", "group": "Notifications", "type": "text", "hint": "treat like a password — anyone who knows it can subscribe",
     "tooltip": "The ntfy.sh topic name notifications are sent to — acts like an unlisted channel. Treat it like a password: anyone who knows it can subscribe to your notifications."},

    {"key": "AI_FILTER_MODE", "label": "AI trade filter", "group": "AI Trade Filter", "type": "select", "options": ["enforce", "shadow", "off"],
     "tooltip": "enforce: Claude confirms or vetoes every breakout before it is traded, and can shrink the position or adjust the target (1R-3R). shadow: Claude's decisions are only logged; every signal trades as plain ORB. off: the filter is not called."},
    {"key": "AI_MIN_CONFIDENCE", "label": "Minimum AI confidence", "group": "AI Trade Filter", "type": "number", "step": 0.05, "min": 0, "hint": "0-1; a CONFIRM below this is treated as a veto",
     "tooltip": "Claude reports the probability the trade reaches +1R before its stop. Confirmations below this threshold are treated as vetoes."},
    {"key": "AI_MAX_STOP_PCT", "label": "Max stop distance", "group": "AI Trade Filter", "type": "percent", "step": 0.1, "hint": "hard limit, enforced in code",
     "tooltip": "Any breakout whose stop is further than this % from entry is skipped, regardless of what the AI says."},

    {"key": "MOMENTUM_ENABLED", "label": "QQQ momentum strategy on", "group": "QQQ Momentum Strategy", "type": "bool",
     "tooltip": "Second strategy run alongside ORB: every 30 minutes from 10:00 to 15:30 ET, go long QQQ above its intraday 'noise band' or short below it, with a trailing stop at the band/VWAP (confirmed over consecutive checks, see below), flat by the close. Backtested 2016-2026."},
    {"key": "MOMENTUM_TARGET_VOL", "label": "Target daily volatility", "group": "QQQ Momentum Strategy", "type": "percent", "step": 0.1, "hint": "published strategy uses 2%; started at 1% (half size)",
     "tooltip": "Position size is chosen so the position's expected daily move is this % of equity, based on QQQ's recent daily volatility."},
    {"key": "MOMENTUM_MAX_LEVERAGE", "label": "Max leverage", "group": "QQQ Momentum Strategy", "type": "number", "step": 0.5, "min": 0, "suffix": "x equity",
     "tooltip": "Cap on the QQQ position's notional as a multiple of account equity (published strategy: 4x; started at 2x)."},
    {"key": "MOMENTUM_ALLOW_SHORTS", "label": "Allow shorting QQQ", "group": "QQQ Momentum Strategy", "type": "bool",
     "tooltip": "If off, the momentum strategy only takes long positions (lower returns but smaller drawdowns in the backtest)."},
    {"key": "MOMENTUM_EXIT_CONFIRM_CHECKS", "label": "Exit after", "group": "QQQ Momentum Strategy", "type": "number", "step": 1, "min": 1, "suffix": "checks in a row",
     "tooltip": "A position is closed only once price has been back through the band/VWAP line at this many 30-minute checks in a row. 1 = the published rule; 2 backtested better (Sharpe 1.19 -> 1.37, max drawdown 20% -> 15%, QQQ 2016-2026)."},

    {"key": "WATCHLIST", "label": "Watchlist (comma-separated symbols)", "group": "Watchlist (Advanced)", "type": "watchlist",
     "tooltip": "The list of symbols the bot scans for opening-range breakouts each trading day."},
]

CURRENT_SETTINGS = {
    field["key"]: getattr(bot_config, field["key"], None) for field in SETTINGS_FIELDS
}


def get_client():
    key = os.getenv("APCA_API_KEY_ID")
    secret = os.getenv("APCA_API_SECRET_KEY")
    if not key or not secret:
        raise SystemExit("Set APCA_API_KEY_ID / APCA_API_SECRET_KEY first.")
    return TradingClient(key, secret, paper=True)


def build_daily_pl_chart(points, width=900, height=240, pad_left=72, pad_right=16, pad_top=16, pad_bottom=36):
    """points: list of (date_str, day trading P&L, QQQ momentum P&L), oldest
    first, one entry per trading day. Returns an inline SVG bar chart with a
    dollar Y axis and a date X axis. Each day's bar is split by strategy:
    gains stack up from $0 and losses stack down, so a day where one strategy
    made money and the other lost shows a segment on each side, with a short
    line marking that day's net.
    """
    if not points:
        return "<p class='muted'>Not enough history yet for a chart.</p>"

    def parts(orb, qqq):
        return [("orb", orb), ("qqq", qqq)]

    ups = [sum(v for _, v in parts(o, q) if v > 0) for _, o, q in points]
    downs = [sum(v for _, v in parts(o, q) if v < 0) for _, o, q in points]
    lo = min(min(downs), 0.0)
    hi = max(max(ups), 0.0)
    span = (hi - lo) or 1.0
    n = len(points)

    plot_w = width - pad_left - pad_right
    plot_h = height - pad_top - pad_bottom
    gap = plot_w / n
    bar_w = max(gap * 0.7, 1.0)

    def y(v):
        return pad_top + (hi - v) / span * plot_h

    zero_y = y(0.0)

    bars = ""
    for i, (d, orb, qqq) in enumerate(points):
        x = pad_left + i * gap + (gap - bar_w) / 2
        net = orb + qqq
        up_base = down_base = 0.0
        segs = ""
        for name, v in parts(orb, qqq):
            if abs(v) < 0.005:
                continue
            if v > 0:
                top, bottom = y(up_base + v), y(up_base)
                up_base += v
            else:
                top, bottom = y(down_base), y(down_base + v)
                down_base += v
            segs += (f'<rect class="pl-seg {name}" x="{x:.1f}" y="{top:.1f}" width="{bar_w:.1f}" '
                     f'height="{max(bottom - top, 1.0):.1f}" rx="2" />')
        if up_base and down_base:   # mixed day: mark the net
            ny = y(net)
            segs += f'<line class="pl-net" x1="{x - 2:.1f}" y1="{ny:.1f}" x2="{x + bar_w + 2:.1f}" y2="{ny:.1f}" />'
        # One invisible full-height hit area per day feeds the JS hover tooltip
        # (data-*); the <title> is a native-tooltip fallback for the raw SVG.
        tip = f"{d}: {fmt_money(net)}\nQQQ momentum: {fmt_money(qqq)}\nDay trading: {fmt_money(orb)}"
        bars += (
            f'<g class="pl-day">{segs}<rect class="pl-bar" x="{pad_left + i * gap:.1f}" y="{pad_top}" '
            f'width="{gap:.1f}" height="{plot_h}" data-date="{d}" data-pl="{fmt_money(net)}" '
            f'data-qqq="{fmt_money(qqq)}" data-orb="{fmt_money(orb)}"><title>{tip}</title></rect></g>'
        )

    # Sample ~8 evenly-spaced date labels across the X axis rather than one per
    # bar — a year of trading days is far too many to label individually.
    n_labels = min(8, n)
    label_idxs = sorted({round(i * (n - 1) / (n_labels - 1)) for i in range(n_labels)}) if n_labels > 1 else [0]
    x_labels = ""
    for i in label_idxs:
        d = points[i][0]
        lx = pad_left + i * gap + gap / 2
        x_labels += (
            f'<text class="pl-axis" x="{lx:.1f}" y="{height - pad_bottom + 18}" '
            f'text-anchor="middle">{d}</text>'
        )

    zero_line = (
        f'<line class="pl-zero" x1="{pad_left}" y1="{zero_y:.1f}" x2="{width - pad_right}" y2="{zero_y:.1f}" />'
    )
    # Gridlines at "nice" round dollar values (1/2/5 x 10^k) inside [lo, hi].
    raw_step = span / 5
    mag = 10 ** math.floor(math.log10(raw_step))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw_step)
    grid_lines = ""
    gv = math.ceil(lo / step) * step
    while gv <= hi + 1e-9:
        gy = y(gv)
        grid_lines += f'<line class="pl-grid" x1="{pad_left}" y1="{gy:.1f}" x2="{width - pad_right}" y2="{gy:.1f}" />'
        grid_lines += (
            f'<text class="pl-axis" x="{pad_left - 8}" y="{gy + 3:.1f}" text-anchor="end">'
            f'{fmt_money(gv).replace(".00", "")}</text>'
        )
        gv += step

    return f"""
    <svg viewBox="0 0 {width} {height}" class="pl-chart">
      {grid_lines}
      {zero_line}
      {bars}
      {x_labels}
    </svg>
    """


def fmt_money(v):
    try:
        n = float(v)
        return f"-${abs(n):,.2f}" if n < 0 else f"${n:,.2f}"
    except (TypeError, ValueError):
        return "—"


def raw_num(v):
    """Numeric value for a td's data-value attribute (sortable), or '' if unavailable."""
    try:
        return f"{float(v):.6f}"
    except (TypeError, ValueError):
        return ""


def fetch_all_orders(client, page_size=500, max_orders=5000):
    """Pages back through the account's ENTIRE order history (all statuses),
    newest first, instead of the single most-recent-50 call this used to make.

    Alpaca's get_orders caps each response at `page_size` (max 500) and only
    ever returns the newest slice unless you walk it backwards yourself: each
    subsequent call passes `until` set to the oldest `submitted_at` seen so
    far, so the next page picks up right before it. Without this, once the
    account has placed more than `page_size` orders total, the oldest ones
    (e.g. the very first trading day) silently fall out of every table that's
    built from the order list — Closed Orders, Income by Day, the P&L chart —
    even though they're still sitting in Alpaca's own history.

    `max_orders` is just a safety cap so a runaway loop can't page forever;
    5000 orders is far more than this bot will place in any realistic
    lookback window.
    """
    all_orders = []
    until = None
    while len(all_orders) < max_orders:
        req = GetOrdersRequest(status=QueryOrderStatus.ALL, limit=page_size, until=until)
        batch = client.get_orders(req)
        if not batch:
            break
        all_orders.extend(batch)
        if len(batch) < page_size:
            break
        until = min(o.submitted_at for o in batch)
    return sorted(all_orders, key=lambda o: o.submitted_at, reverse=True)


def _filled_qty(o):
    """Shares that actually traded. Counts orders cancelled after a partial
    fill (status "canceled", filled_qty > 0) - skipping them left phantom lots."""
    return float(getattr(o, "filled_qty", None) or 0)


def _fills(orders):
    """(order, qty, price) for each order's OWN fill, oldest first.

    When the bot reprices (replaces) a partly filled order, Alpaca carries the
    earlier fill into the replacement: filled_qty / filled_avg_price are
    cumulative over the whole replace chain. Counting every order in the
    chain at face value booked the same shares again (2026-11-02 TTWO: a
    406-share take-profit fill counted twice, +$354 too much and a phantom
    short). Subtract what the order it replaced had already filled.
    """
    by_id = {str(o.id): o for o in orders}
    out = []
    for o in orders:
        if not (o.side and o.filled_avg_price and _filled_qty(o) > 0):
            continue
        qty, price = _filled_qty(o), float(o.filled_avg_price)
        prev = by_id.get(str(getattr(o, "replaces", None) or ""))
        prev_qty = _filled_qty(prev) if prev is not None and prev.filled_avg_price else 0.0
        if prev_qty > 0 and qty >= prev_qty:
            cost = qty * price - prev_qty * float(prev.filled_avg_price)
            qty -= prev_qty
            if qty <= 1e-9:
                continue
            price = cost / qty
        out.append((o, qty, price))
    out.sort(key=lambda f: f[0].filled_at or f[0].submitted_at)
    return out


def build_closed_trades(orders):
    """FIFO-matches filled orders per symbol (in chronological order) into
    closed round-trip trades, each with its own P&L. Handles both directions:
    a long (buy, later sell) and a short (sell first, later buy back to cover,
    e.g. the QQQ momentum strategy's short side). A fill that's bigger than
    the open position closes it and opens a new one the other way. Partial
    matches become their own closed-trade rows.

    Every row has buy_price / sell_price, so P&L = shares * (sell - buy) for
    both directions; "side" says which came first. Called with the full
    paginated order history (see `fetch_all_orders`), not just the newest 50.
    """
    lots = defaultdict(deque)  # symbol -> deque[[signed qty, price]]  (+ long, - short)
    closed = []

    for o, qty, price in _fills(orders):
        side = o.side.value
        if side not in ("buy", "sell"):
            continue
        filled_at = o.filled_at or o.submitted_at
        sign = 1 if side == "buy" else -1
        queue = lots[o.symbol]
        remaining = qty
        # Close open lots on the other side first (FIFO).
        while remaining > 1e-9 and queue and (queue[0][0] > 0) != (sign > 0):
            lot = queue[0]
            matched = min(remaining, abs(lot[0]))
            if lot[0] > 0:   # closing a long: bought at lot price, selling now
                buy_price, sell_price, trade_side = lot[1], price, "long"
                gain_pct = (sell_price - buy_price) / buy_price * 100 if buy_price else 0.0
            else:            # covering a short: sold at lot price, buying back now
                buy_price, sell_price, trade_side = price, lot[1], "short"
                gain_pct = (sell_price - buy_price) / sell_price * 100 if sell_price else 0.0
            closed.append({
                "symbol": o.symbol,
                "side": trade_side,
                "shares": matched,
                "buy_price": buy_price,
                "sell_price": sell_price,
                "pl": matched * (sell_price - buy_price),
                "gain_pct": gain_pct,
                "transaction_date": filled_at,
            })
            lot[0] -= matched * (1 if lot[0] > 0 else -1)
            remaining -= matched
            if abs(lot[0]) <= 1e-9:
                queue.popleft()
        # Whatever is left opens (or adds to) a position in this order's direction.
        if remaining > 1e-9:
            queue.append([sign * remaining, price])

    closed.sort(key=lambda t: t["transaction_date"], reverse=True)
    return closed


def order_outcomes(orders):
    """What each filled order did, for the Recent Orders table: {order id: info}.

    FIFO-matches fills per symbol the same way build_closed_trades does, but
    keeps the result per ORDER, so a row can say e.g. "Sell - close long"
    together with the price the position was opened at and the profit or
    loss that closing it actually realized. Opening orders get the shares
    still open (0 once a later order closed them).
    """
    lots = defaultdict(deque)  # symbol -> deque[[signed qty, price, opening order id]]
    info = {}
    for o, qty, price in _fills(orders):
        side = o.side.value
        if side not in ("buy", "sell"):
            continue
        sign = 1 if side == "buy" else -1
        queue = lots[o.symbol]
        remaining, closed_qty, entry_cost, pl, closed_kind = qty, 0.0, 0.0, 0.0, None
        while remaining > 1e-9 and queue and (queue[0][0] > 0) != (sign > 0):
            lot = queue[0]
            matched = min(remaining, abs(lot[0]))
            closed_kind = "long" if lot[0] > 0 else "short"
            pl += matched * ((price - lot[1]) if lot[0] > 0 else (lot[1] - price))
            entry_cost += matched * lot[1]
            closed_qty += matched
            opener = info.get(lot[2])
            if opener:
                opener["open_qty"] -= matched
            lot[0] -= matched * (1 if lot[0] > 0 else -1)
            remaining -= matched
            if abs(lot[0]) <= 1e-9:
                queue.popleft()
        rec = {"open_qty": 0.0}
        if closed_qty > 0:
            entry = entry_cost / closed_qty
            rec.update(kind="close_" + closed_kind, entry=entry, pl=pl, closed_qty=closed_qty,
                       gain=(pl / entry_cost * 100) if entry_cost else None)
        if remaining > 1e-9:
            queue.append([sign * remaining, price, str(o.id)])
            rec["open_qty"] = remaining
            if closed_qty == 0:
                rec["kind"] = "open_long" if sign > 0 else "open_short"
        info[str(o.id)] = rec
    open_lots = {sym: [list(l) for l in q] for sym, q in lots.items() if q}
    return info, open_lots


ACTION_LABELS = {
    "open_long": "Buy &middot; open long",
    "close_long": "Sell &middot; close long",
    "open_short": "Sell short &middot; open",
    "close_short": "Buy to cover &middot; close short",
}


def generate(client=None):
    """Regenerates docs/index.html from the current Alpaca account state.

    Pass an already-connected TradingClient to reuse (e.g. from live_bot.py,
    so this doesn't open a second connection); omit it to create one, which
    is what happens when dashboard.py is run standalone.
    """
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    # Tell GitHub Pages not to run this folder through Jekyll (its default site
    # generator) — without this, Jekyll can fail to build a plain hand-written
    # HTML file and the page never deploys. Recreated every run so it's never
    # accidentally missing.
    open(os.path.join(OUTPUT_DIR, ".nojekyll"), "w").close()

    if client is None:
        client = get_client()

    account = client.get_account()
    positions = client.get_all_positions()

    # Full order history (paginated, all statuses) — used for Closed Orders /
    # Income by Day / the P&L chart, so early trading days never fall out of
    # those totals as the account accumulates more than 50 orders. The
    # "Recent Orders (Last 50)" table and the open-orders list below still
    # only need the newest slice of this, which `all_orders` is already
    # sorted for.
    all_orders = fetch_all_orders(client)
    orders = all_orders[:50]


    generated_at = datetime.now(ET).strftime("%Y-%m-%d %I:%M %p ET")
    # Compact form for the header ("Oct 1, 3:49 PM ET"); full stamp in its tooltip.
    _now = datetime.now(ET)
    generated_at_html = (f'<span class="upd-date">{_now:%b} {_now.day}, </span>'
                         f'<span class="upd-time">{_now.hour % 12 or 12}:{_now:%M %p} ET</span>')
    # Build stamp: the page compares it with the published copy to spot a newer version.
    generated_epoch = int(datetime.now(ET).timestamp())

    # Company names aren't on the Position/Order objects — look each one up via
    # the assets endpoint. Cached per-symbol since the same symbol often shows
    # up in both the positions table and many rows of the orders table.
    _name_cache = {}

    def company_name(symbol):
        if symbol not in _name_cache:
            try:
                _name_cache[symbol] = client.get_asset(symbol).name
            except Exception:
                _name_cache[symbol] = symbol
        return _name_cache[symbol]

    # Current/previous-close price snapshots for every symbol that appears in
    # the orders table, so "Last Price" / "Daily Change" etc. can be shown for
    # order rows the same way they're shown for open positions (positions get
    # this data directly from the Position object; orders don't carry it).
    order_symbols = sorted({o.symbol for o in orders}) if orders else []
    snapshots = {}
    if order_symbols:
        try:
            data_client = StockHistoricalDataClient(
                os.getenv("APCA_API_KEY_ID"), os.getenv("APCA_API_SECRET_KEY")
            )
            snapshots = data_client.get_stock_snapshot(
                StockSnapshotRequest(symbol_or_symbols=order_symbols, feed="iex")
            )
        except Exception:
            snapshots = {}

    def snapshot_prices(symbol):
        """Returns (current_price, lastday_price) or (None, None) if unavailable."""
        snap = snapshots.get(symbol)
        if not snap:
            return None, None
        current = None
        if getattr(snap, "latest_trade", None) is not None:
            current = float(snap.latest_trade.price)
        elif getattr(snap, "daily_bar", None) is not None:
            current = float(snap.daily_bar.close)
        lastday = None
        if getattr(snap, "previous_daily_bar", None) is not None:
            lastday = float(snap.previous_daily_bar.close)
        return current, lastday

    positions_rows = ""
    total_cost_basis = total_mkt_value = total_pl = total_todays_change = 0.0
    if positions:
        for p in positions:
            qty = float(p.qty)
            current_price = float(p.current_price)
            avg_entry = float(p.avg_entry_price)
            cost_basis = float(p.cost_basis)
            mkt_value = float(p.market_value)
            pl = float(p.unrealized_pl)
            gain_pct = float(p.unrealized_plpc) * 100

            lastday_price = float(p.lastday_price) if p.lastday_price is not None else current_price
            daily_price_change = current_price - lastday_price
            daily_pct_change = (
                float(p.change_today) * 100 if p.change_today is not None
                else (daily_price_change / lastday_price * 100 if lastday_price else 0.0)
            )
            todays_change = qty * daily_price_change  # today's $ P&L on the position, separate from total unrealized P&L

            total_cost_basis += cost_basis
            total_mkt_value += mkt_value
            total_pl += pl
            total_todays_change += todays_change

            pl_class = "pos" if pl >= 0 else "neg"
            gain_class = "pos" if gain_pct >= 0 else "neg"
            daily_class = "pos" if daily_price_change >= 0 else "neg"
            todays_class = "pos" if todays_change >= 0 else "neg"

            positions_rows += f"""
            <tr>
              <td data-value="{p.symbol}">{p.symbol}</td>
              <td data-value="{company_name(p.symbol)}">{company_name(p.symbol)}</td>
              <td class="num" data-value="{raw_num(qty)}">{p.qty}</td>
              <td class="num" data-value="{raw_num(current_price)}">{fmt_money(current_price)}</td>
              <td class="num" data-value="{raw_num(avg_entry)}">{fmt_money(avg_entry)}</td>
              <td class="num" data-value="{raw_num(cost_basis)}">{fmt_money(cost_basis)}</td>
              <td class="num" data-value="{raw_num(mkt_value)}">{fmt_money(mkt_value)}</td>
              <td class="num {pl_class}" data-value="{raw_num(pl)}">{fmt_money(pl)}</td>
              <td class="num {gain_class}" data-value="{raw_num(gain_pct)}">{gain_pct:+.2f}%</td>
              <td class="num {daily_class}" data-value="{raw_num(daily_price_change)}">{fmt_money(daily_price_change)}</td>
              <td class="num {daily_class}" data-value="{raw_num(daily_pct_change)}">{daily_pct_change:+.2f}%</td>
              <td class="num {todays_class}" data-value="{raw_num(todays_change)}">{fmt_money(todays_change)}</td>
            </tr>"""

        total_pl_class = "pos" if total_pl >= 0 else "neg"
        total_todays_class = "pos" if total_todays_change >= 0 else "neg"
        positions_rows += f"""
            <tr class="totals-row">
              <td>Total</td>
              <td></td>
              <td></td>
              <td></td>
              <td></td>
              <td class="num">{fmt_money(total_cost_basis)}</td>
              <td class="num">{fmt_money(total_mkt_value)}</td>
              <td class="num {total_pl_class}">{fmt_money(total_pl)}</td>
              <td></td>
              <td></td>
              <td></td>
              <td class="num {total_todays_class}">{fmt_money(total_todays_change)}</td>
            </tr>"""
    else:
        positions_rows = "<tr><td colspan='12' class='muted'>No open positions</td></tr>"

    # Current Open Orders — pending (not yet filled/canceled/etc.) orders. The
    # bot places bracket orders (OrderClass.BRACKET) for every position: a
    # take-profit limit-sell leg (status "new", carries limit_price) and a
    # stop-loss stop-sell leg (status "held" while the take-profit leg is
    # live, carries stop_price instead) — so each open position shows up as
    # two rows here, one per exit leg, not two separate attempts to sell the
    # same shares. "Purchase Price" is that position's avg entry price
    # (looked up by symbol from the positions we already fetched above);
    # projected P&L / projected stop-loss compare each leg's own trigger
    # price against that entry price. An order with no matching open
    # position (e.g. a fresh entry order that hasn't filled yet), no limit
    # price, or no stop price shows "—" in the columns that don't apply,
    # since there's no basis to project from.
    TERMINAL_ORDER_STATUSES = {
        "filled", "canceled", "expired", "rejected", "done_for_day", "replaced",
    }
    positions_by_symbol = {p.symbol: p for p in positions} if positions else {}
    open_orders = [
        o for o in orders
        if (o.status.value if o.status else "") not in TERMINAL_ORDER_STATUSES
    ]
    open_orders_rows = ""
    total_projected_pl = total_projected_cost_basis = 0.0
    total_stop_pl = total_stop_cost_basis = 0.0
    total_current_mkt_value = 0.0
    if open_orders:
        for o in open_orders:
            submitted_dt = o.submitted_at.astimezone(ET)
            submitted = submitted_dt.strftime("%Y-%m-%d %I:%M %p")
            side = o.side.value if o.side else "—"
            status = o.status.value if o.status else "—"
            side_class = "pos" if side == "buy" else "neg"
            qty = float(o.qty) if o.qty else 0.0
            limit_price = float(o.limit_price) if o.limit_price else None
            stop_price = float(o.stop_price) if getattr(o, "stop_price", None) else None
            current_price, _ = snapshot_prices(o.symbol)

            pos = positions_by_symbol.get(o.symbol)
            purchase_price = float(pos.avg_entry_price) if pos is not None else None
            delta_price = (
                current_price - purchase_price
                if (purchase_price is not None and current_price is not None) else None
            )
            current_mkt_value = qty * delta_price if delta_price is not None else None
            if current_mkt_value is not None:
                total_current_mkt_value += current_mkt_value

            limit_minus_purchase = (
                limit_price - purchase_price
                if (limit_price is not None and purchase_price is not None) else None
            )

            if limit_price is not None and purchase_price is not None:
                per_share = (limit_price - purchase_price) if side == "sell" else (purchase_price - limit_price)
                projected_pl = qty * per_share
                projected_pct = (per_share / purchase_price * 100) if purchase_price else None
                total_projected_pl += projected_pl
                total_projected_cost_basis += qty * purchase_price
            else:
                projected_pl = None
                projected_pct = None

            if stop_price is not None and purchase_price is not None:
                stop_per_share = (stop_price - purchase_price) if side == "sell" else (purchase_price - stop_price)
                projected_stop_pl = qty * stop_per_share
                projected_stop_pct = (stop_per_share / purchase_price * 100) if purchase_price else None
                total_stop_pl += projected_stop_pl
                total_stop_cost_basis += qty * purchase_price
            else:
                projected_stop_pl = None
                projected_stop_pct = None

            delta_class = "pos" if (delta_price is not None and delta_price >= 0) else ("neg" if delta_price is not None else "")
            limit_minus_purchase_class = "pos" if (limit_minus_purchase is not None and limit_minus_purchase >= 0) else ("neg" if limit_minus_purchase is not None else "")
            pl_class = "pos" if (projected_pl is not None and projected_pl >= 0) else ("neg" if projected_pl is not None else "")
            pct_class = "pos" if (projected_pct is not None and projected_pct >= 0) else ("neg" if projected_pct is not None else "")
            stop_pl_class = "pos" if (projected_stop_pl is not None and projected_stop_pl >= 0) else ("neg" if projected_stop_pl is not None else "")
            stop_pct_class = "pos" if (projected_stop_pct is not None and projected_stop_pct >= 0) else ("neg" if projected_stop_pct is not None else "")

            open_orders_rows += f"""
            <tr>
              <td data-value="{submitted_dt.isoformat()}">{submitted}</td>
              <td data-value="{o.symbol}">{o.symbol}</td>
              <td data-value="{company_name(o.symbol)}">{company_name(o.symbol)}</td>
              <td class="{side_class}" data-value="{side}">{side.upper()}</td>
              <td class="num" data-value="{raw_num(qty)}">{o.qty}</td>
              <td data-value="{status}">{status}</td>
              <td class="num" data-value="{raw_num(current_price)}">{fmt_money(current_price) if current_price is not None else "—"}</td>
              <td class="num" data-value="{raw_num(current_mkt_value)}">{fmt_money(current_mkt_value) if current_mkt_value is not None else "—"}</td>
              <td class="num" data-value="{raw_num(purchase_price)}">{fmt_money(purchase_price) if purchase_price is not None else "—"}</td>
              <td class="num {delta_class}" data-value="{raw_num(delta_price)}">{fmt_money(delta_price) if delta_price is not None else "—"}</td>
              <td class="num" data-value="{raw_num(limit_price)}">{fmt_money(limit_price) if limit_price is not None else "—"}</td>
              <td class="num {limit_minus_purchase_class}" data-value="{raw_num(limit_minus_purchase)}">{fmt_money(limit_minus_purchase) if limit_minus_purchase is not None else "—"}</td>
              <td class="num {pl_class}" data-value="{raw_num(projected_pl)}">{fmt_money(projected_pl) if projected_pl is not None else "—"}</td>
              <td class="num {pct_class}" data-value="{raw_num(projected_pct)}">{f"{projected_pct:+.2f}%" if projected_pct is not None else "—"}</td>
              <td class="num" data-value="{raw_num(stop_price)}">{fmt_money(stop_price) if stop_price is not None else "—"}</td>
              <td class="num {stop_pl_class}" data-value="{raw_num(projected_stop_pl)}">{fmt_money(projected_stop_pl) if projected_stop_pl is not None else "—"}</td>
              <td class="num {stop_pct_class}" data-value="{raw_num(projected_stop_pct)}">{f"{projected_stop_pct:+.2f}%" if projected_stop_pct is not None else "—"}</td>
            </tr>"""

        total_projected_pct = (total_projected_pl / total_projected_cost_basis * 100) if total_projected_cost_basis else None
        total_stop_pct = (total_stop_pl / total_stop_cost_basis * 100) if total_stop_cost_basis else None
        total_pl_class = "pos" if total_projected_pl >= 0 else "neg"
        total_pct_class = "pos" if (total_projected_pct is not None and total_projected_pct >= 0) else ""
        total_stop_pl_class = "pos" if total_stop_pl >= 0 else "neg"
        total_stop_pct_class = "pos" if (total_stop_pct is not None and total_stop_pct >= 0) else ""
        total_current_mkt_value_class = "pos" if total_current_mkt_value >= 0 else "neg"
        open_orders_rows += f"""
            <tr class="totals-row">
              <td>Total</td>
              <td></td>
              <td></td>
              <td></td>
              <td></td>
              <td></td>
              <td></td>
              <td class="num {total_current_mkt_value_class}">{fmt_money(total_current_mkt_value)}</td>
              <td></td>
              <td></td>
              <td></td>
              <td></td>
              <td class="num {total_pl_class}">{fmt_money(total_projected_pl)}</td>
              <td class="num {total_pct_class}">{f"{total_projected_pct:+.2f}%" if total_projected_pct is not None else "—"}</td>
              <td></td>
              <td class="num {total_stop_pl_class}">{fmt_money(total_stop_pl)}</td>
              <td class="num {total_stop_pct_class}">{f"{total_stop_pct:+.2f}%" if total_stop_pct is not None else "—"}</td>
            </tr>"""
    else:
        open_orders_rows = "<tr><td colspan='17' class='muted'>No open orders</td></tr>"

    orders_rows = ""
    order_statuses_seen = set()
    # Per-order outcome from the FULL order history, so a closing order in the
    # newest 50 still finds the order that opened it.
    outcomes, open_lots = order_outcomes(all_orders)
    # Handed to the page so the live Refresh can label orders placed after this
    # build the same way (it continues the matching from these open lots).
    recent_ids = {str(o.id) for o in all_orders[:200]}
    order_outcomes_json = json.dumps({"known": {k: v for k, v in outcomes.items() if k in recent_ids},
                                      "lots": open_lots}).replace("</", "<\\/")
    if orders:
        for o in orders:
            submitted_dt = o.submitted_at.astimezone(ET)
            submitted = submitted_dt.strftime("%Y-%m-%d %I:%M %p")
            side = o.side.value if o.side else "—"
            status = o.status.value if o.status else "—"
            order_statuses_seen.add(status)
            filled_price = float(o.filled_avg_price) if o.filled_avg_price else None
            qty = float(o.qty) if o.qty else 0.0
            current_price, _ = snapshot_prices(o.symbol)

            # What the order did, and its result:
            #  - a CLOSING order shows the profit/loss it locked in, against the
            #    price the position was opened at (Entry Price);
            #  - an OPENING order still held shows the open profit/loss at the
            #    last price (marked "open"); once closed, its result is on the
            #    closing order's row, so it shows "closed" instead of a number.
            oc = outcomes.get(str(o.id))
            kind = oc.get("kind") if oc else None
            action = ACTION_LABELS.get(kind, side.upper())
            action_class = "act-close" if kind and kind.startswith("close") else "act-open"
            entry = pl = gain = None
            pl_note = ""
            if kind and kind.startswith("close"):
                entry, pl, gain = oc["entry"], oc["pl"], oc["gain"]
            elif kind and oc["open_qty"] > 1e-9 and current_price is not None and filled_price:
                sign = 1 if kind == "open_long" else -1
                pl = sign * oc["open_qty"] * (current_price - filled_price)
                gain = sign * (current_price - filled_price) / filled_price * 100
                pl_note = ' <span class="muted pl-note">open</span>'
            elif kind and oc["open_qty"] > 1e-9:
                pl_note = '<span class="muted pl-note">still open</span>'
            elif kind:
                pl_note = '<span class="muted pl-note">closed &ndash; see close row</span>'

            pl_class = "pos" if (pl is not None and pl >= 0) else ("neg" if pl is not None else "")
            gain_class = "pos" if (gain is not None and gain >= 0) else ("neg" if gain is not None else "")
            pl_html = (fmt_money(pl) + pl_note) if pl is not None else (pl_note or "—")

            orders_rows += f"""
            <tr data-status="{status}">
              <td data-value="{submitted_dt.isoformat()}">{submitted}</td>
              <td data-value="{o.symbol}">{o.symbol}</td>
              <td data-value="{company_name(o.symbol)}">{company_name(o.symbol)}</td>
              <td class="{action_class}" data-value="{kind or side}">{action}</td>
              <td class="num" data-value="{raw_num(qty)}">{o.qty}</td>
              <td data-value="{status}">{status}</td>
              <td class="num" data-value="{raw_num(filled_price)}">{fmt_money(filled_price) if filled_price is not None else "—"}</td>
              <td class="num" data-value="{raw_num(entry)}">{fmt_money(entry) if entry is not None else "—"}</td>
              <td class="num {pl_class}" data-value="{raw_num(pl)}">{pl_html}</td>
              <td class="num {gain_class}" data-value="{raw_num(gain)}">{f"{gain:+.2f}%" if gain is not None else "—"}</td>
              <td class="num" data-value="{raw_num(current_price)}">{fmt_money(current_price) if current_price is not None else "—"}</td>
            </tr>"""
    else:
        orders_rows = "<tr><td colspan='11' class='muted'>No orders yet</td></tr>"

    # Match on the full history (so FIFO lots line up), then keep the trades
    # closed from STATS_START_DATE on.
    closed_trades = [t for t in build_closed_trades(all_orders)
                     if t["transaction_date"].astimezone(ET).strftime("%Y-%m-%d") >= STATS_START_DATE]

    def closed_table_rows(trades, empty_msg):
        """Rows (plus a Total row) for a Closed Orders-style table; returns
        (rows html, total P&L)."""
        rows = ""
        total_closed_pl = 0.0
        total_purchase_cost = 0.0  # sum of shares * buy_price, across all closed trades
        total_sell_proceeds = 0.0  # sum of shares * sell_price, across all closed trades
        if trades:
            for t in trades:
                tx_dt = t["transaction_date"].astimezone(ET)
                pl = t["pl"]
                gain_pct = t["gain_pct"]
                total_closed_pl += pl
                total_purchase_cost += t["shares"] * t["buy_price"]
                total_sell_proceeds += t["shares"] * t["sell_price"]
                pl_class = "pos" if pl >= 0 else "neg"
                gain_class = "pos" if gain_pct >= 0 else "neg"
                rows += f"""
                <tr>
                  <td data-value="{tx_dt.isoformat()}">{tx_dt.strftime("%Y-%m-%d %I:%M %p")}</td>
                  <td data-value="{t['symbol']}">{t['symbol']}{' <span class="muted">(short)</span>' if t.get('side') == 'short' else ''}</td>
                  <td data-value="{company_name(t['symbol'])}">{company_name(t['symbol'])}</td>
                  <td class="num" data-value="{raw_num(t['shares'])}">{t['shares']:g}</td>
                  <td class="num" data-value="{raw_num(t['buy_price'])}">{fmt_money(t['buy_price'])}</td>
                  <td class="num" data-value="{raw_num(t['sell_price'])}">{fmt_money(t['sell_price'])}</td>
                  <td class="num {pl_class}" data-value="{raw_num(pl)}">{fmt_money(pl)}</td>
                  <td class="num {gain_class}" data-value="{raw_num(gain_pct)}">{gain_pct:+.2f}%</td>
                </tr>"""
            total_class = "pos" if total_closed_pl >= 0 else "neg"
            # Overall % gain/loss for the totals row: total P&L over total capital put
            # in (sum of purchase costs) — the same "$ out vs $ back" basis used for
            # each individual row, just aggregated, rather than an average of the
            # per-trade percentages (which would let a tiny trade's swing skew the
            # total as much as a big one).
            total_gain_pct = (total_closed_pl / total_purchase_cost * 100) if total_purchase_cost else 0.0
            total_gain_class = "pos" if total_gain_pct >= 0 else "neg"
            rows += f"""
                <tr class="totals-row">
                  <td>Total</td>
                  <td></td>
                  <td></td>
                  <td></td>
                  <td class="num">{fmt_money(total_purchase_cost)}</td>
                  <td class="num">{fmt_money(total_sell_proceeds)}</td>
                  <td class="num {total_class}">{fmt_money(total_closed_pl)}</td>
                  <td class="num {total_gain_class}">{total_gain_pct:+.2f}%</td>
                </tr>"""
        else:
            rows = f"<tr><td colspan='8' class='muted'>{empty_msg}</td></tr>"
        return rows, total_closed_pl

    closed_rows, total_closed_pl = closed_table_rows(closed_trades, "No closed trades yet")
    # The QQQ momentum strategy (Concretum Bands) is the only thing that trades
    # MOMENTUM_SYMBOL, so its closed orders are the closed trades in that symbol.
    momentum_symbol = getattr(bot_config, "MOMENTUM_SYMBOL", "QQQ")
    qqq_closed_rows, _ = closed_table_rows([t for t in closed_trades if t["symbol"] == momentum_symbol],
                                           f"No closed {momentum_symbol} momentum trades yet")

    # Date filter bar (quick range + From/To + Reset) above a table; the JS in the
    # page (dfRange etc.) hides rows outside the range and recomputes its Total row.
    def date_filter_html(table_id):
        ranges = [("all", "Show All"), ("today", "Today"), ("last7", "Last 7 Days"), ("month", "Current Month"),
                  ("prevmonth", "Last Month"), ("ytd", "Current Year"), ("lastyear", "Last Year"),
                  ("last3m", "Last 3 Months"), ("last6m", "Last 6 Months"), ("last12m", "Last 12 Months")]
        opts = "".join(f'<option value="{v}"{" selected" if v == "month" else ""}>{t}</option>' for v, t in ranges)
        opts += '<option value="custom" hidden>Custom dates</option>'
        return (f'<div class="date-filter" data-table="{table_id}">'
                f'<select class="df-range" aria-label="Date range" onchange="dfRange(\'{table_id}\')">{opts}</select>'
                f'<label>From <input type="date" class="df-from" onchange="dfCustom(\'{table_id}\')"></label>'
                f'<label>To <input type="date" class="df-to" onchange="dfCustom(\'{table_id}\')"></label>'
                f'<button type="button" class="dl-btn" onclick="dfReset(\'{table_id}\')" title="Back to Current Month">&#8634; Reset Filter</button>'
                f'</div>')

    daily_filter, qqq_closed_filter, closed_filter = (date_filter_html(t) for t in ("dailyTable", "qqqClosedTable", "closedTable"))

    # Income by Day — closed_trades rolled up per calendar date (ET), drawn
    # from the full paginated order history, so every trading day since the
    # account started shows up here, not just the most recent ones.
    daily = defaultdict(lambda: {"trades": 0, "cost_basis": 0.0, "sold_cost": 0.0, "pl": 0.0, "qqq_pl": 0.0})
    for t in closed_trades:
        day = t["transaction_date"].astimezone(ET).strftime("%Y-%m-%d")
        d = daily[day]
        d["trades"] += 1
        d["cost_basis"] += t["shares"] * t["buy_price"]
        d["sold_cost"] += t["shares"] * t["sell_price"]
        d["pl"] += t["pl"]
        if t["symbol"] == momentum_symbol:
            d["qqq_pl"] += t["pl"]

    daily_rows = ""
    if daily:
        for day in sorted(daily.keys(), reverse=True):
            d = daily[day]
            gain_pct = (d["pl"] / d["cost_basis"] * 100) if d["cost_basis"] else 0.0
            pl_class = "pos" if d["pl"] >= 0 else "neg"
            gain_class = "pos" if gain_pct >= 0 else "neg"
            daily_rows += f"""
            <tr>
              <td data-value="{day}">{day}</td>
              <td class="num" data-value="{raw_num(d['trades'])}">{d['trades']}</td>
              <td class="num" data-value="{raw_num(d['cost_basis'])}">{fmt_money(d['cost_basis'])}</td>
              <td class="num" data-value="{raw_num(d['sold_cost'])}">{fmt_money(d['sold_cost'])}</td>
              <td class="num {pl_class}" data-value="{raw_num(d['pl'])}">{fmt_money(d['pl'])}</td>
              <td class="num {gain_class}" data-value="{raw_num(gain_pct)}">{gain_pct:+.2f}%</td>
            </tr>"""
        total_daily_trades = sum(d["trades"] for d in daily.values())
        total_daily_cost_basis = sum(d["cost_basis"] for d in daily.values())
        total_daily_sold_cost = sum(d["sold_cost"] for d in daily.values())
        total_daily_pl = sum(d["pl"] for d in daily.values())
        total_daily_gain_pct = (total_daily_pl / total_daily_cost_basis * 100) if total_daily_cost_basis else 0.0
        total_daily_pl_class = "pos" if total_daily_pl >= 0 else "neg"
        total_daily_gain_class = "pos" if total_daily_gain_pct >= 0 else "neg"
        daily_rows += f"""
            <tr class="totals-row">
              <td>Total</td>
              <td class="num">{total_daily_trades}</td>
              <td class="num">{fmt_money(total_daily_cost_basis)}</td>
              <td class="num">{fmt_money(total_daily_sold_cost)}</td>
              <td class="num {total_daily_pl_class}">{fmt_money(total_daily_pl)}</td>
              <td class="num {total_daily_gain_class}">{total_daily_gain_pct:+.2f}%</td>
            </tr>"""
    else:
        daily_rows = "<tr><td colspan='6' class='muted'>No closed trades yet</td></tr>"

    # Status filter checkboxes — built from whatever statuses actually showed up
    # in the last 50 orders, so the filter row never shows a status with zero
    # matching rows. "Filled" starts checked by default; every other status
    # (canceled, etc.) starts unchecked so the table opens focused on filled
    # orders, and the user can opt back in to the rest.
    status_filters_html = ""
    for status in sorted(order_statuses_seen):
        label = status.replace("_", " ").title()
        checked_attr = "checked " if status == "filled" else ""
        status_filters_html += (
            f'<label class="filter-chip">'
            f'<input type="checkbox" class="status-filter" value="{status}" {checked_attr}'
            f'onchange="filterOrders()"> {label}</label>'
        )
    if not status_filters_html:
        status_filters_html = '<span class="muted">No orders yet</span>'

    # Chart data mirrors the Income by Day table exactly (same `daily` dict,
    # same per-day P&L), just sorted oldest-first for left-to-right plotting.
    # Each point is (day, day trading P&L, QQQ momentum P&L) for the split bars.
    daily_pl_points = [(day, daily[day]["pl"] - daily[day]["qqq_pl"], daily[day]["qqq_pl"])
                       for day in sorted(daily.keys())]

    # Avg. Daily Profit = Realized P&L / the trading days it took (days with at
    # least one closed trade since STATS_START_DATE, i.e. the Income by Day
    # rows); Est. Annual = that x a year of trading days.
    TRADING_DAYS_PER_YEAR = 252
    trading_days = len(daily)
    avg_daily_pl = (total_closed_pl / trading_days) if trading_days else None
    est_annual_pl = (avg_daily_pl * TRADING_DAYS_PER_YEAR) if avg_daily_pl is not None else None
    # Hover pop-ups on the three P&L cards split each number into the QQQ
    # momentum strategy and day trading (everything else, i.e. ORB).
    qqq_trades = [t for t in closed_trades if t["symbol"] == momentum_symbol]
    qqq_pl = sum(t["pl"] for t in qqq_trades)
    orb_pl = total_closed_pl - qqq_pl
    n_qqq, n_orb = len(qqq_trades), len(closed_trades) - len(qqq_trades)

    def _pop(rows, note):
        # Each part's share of the Total row (the last one); shares add up to
        # 100%, so a part can read over 100% when the other part is a loss.
        total = rows[-1][2]
        def cells(v):
            pct = f"{v / total * 100:.1f}%" if abs(total) > 0.005 else "—"
            return (f'<td class="num {"pos" if v >= 0 else "neg"}">{fmt_money(v)}</td>'
                    f'<td class="num pop-pct">{pct}</td>')
        body = "".join(
            f'<tr><td><span class="pop-key {k}"></span>{name}</td>{cells(v)}</tr>' if k else
            f'<tr class="pop-total"><td>{name}</td>{cells(v)}</tr>'
            for k, name, v in rows)
        return f'<div class="card-pop"><table>{body}</table><div class="pop-note">{note}</div></div>'

    def _split_pop(scale, note):
        if not trading_days:
            return ""
        s_ = scale if scale is not None else 1
        return _pop([("qqq", "QQQ momentum", qqq_pl * s_), ("orb", "Day trading", orb_pl * s_),
                     (None, "Total", total_closed_pl * s_)], note)

    def _pl_card(label, value, pop, card_id):
        cls_card = "" if value is None else ("pos-card" if value >= 0 else "neg-card")
        cls_val = "" if value is None else ("pos" if value >= 0 else "neg")
        return (f'<div id="{card_id}" class="card {cls_card}{" has-pop" if pop else ""}"{" tabindex=0" if pop else ""}>'
                f'<div class="label">{label}</div>'
                f'<div class="value {cls_val}">{fmt_money(value) if value is not None else "—"}</div>{pop}</div>')
    realized_card = _pl_card("Realized P&amp;L", total_closed_pl, _split_pop(
        None, f"{n_qqq} QQQ momentum and {n_orb} day trading closed trades since {STATS_START_DATE}"), "realizedCard")
    avg_daily_card = _pl_card("Avg. Daily Profit", avg_daily_pl, _split_pop(
        1 / trading_days if trading_days else None,
        f"Each strategy's realized P&amp;L divided by the {trading_days} trading days with closed trades since {STATS_START_DATE}"), "avgDailyCard")
    est_annual_card = _pl_card("Est. Annual Realized P&amp;L", est_annual_pl, _split_pop(
        TRADING_DAYS_PER_YEAR / trading_days if trading_days else None,
        f"Avg. Daily Profit x {TRADING_DAYS_PER_YEAR} trading days a year"), "estAnnualCard")
    # Every closed trade as [ET date, is QQQ momentum, P&L], so the page can
    # recompute these cards for the date range picked in a table's date filter.
    stats_trades_json = json.dumps([[t["transaction_date"].astimezone(ET).strftime("%Y-%m-%d"),
                                     1 if t["symbol"] == momentum_symbol else 0, round(t["pl"], 2)]
                                    for t in closed_trades])
    # The account as of this build, for the Equity / Cash / Buying Power / Open
    # Positions cards when one strategy is picked (see renderAccountCards).
    account_json = json.dumps({
        "equity": float(account.equity), "cash": float(account.cash),
        "buying_power": float(account.buying_power),
        "multiplier": float(getattr(account, "multiplier", None) or 1),
        "positions": [{"symbol": p.symbol, "cost_basis": float(p.cost_basis or 0),
                       "market_value": float(p.market_value or 0)} for p in positions],
    })
    # Three versions (both strategies / QQQ momentum only / day trading only), each with its own Y scale;
    # the two checkboxes above the chart pick which one shows (owner request 2026-11-25).
    daily_pl_chart_html = (
        '<div class="pl-view" data-view="both">'
        + build_daily_pl_chart(daily_pl_points, height=400)  # taller, to fill a panel as tall as the QQQ one beside it
        + '</div><div class="pl-view" data-view="qqq" hidden>'
        + build_daily_pl_chart([(d, 0.0, q) for d, o, q in daily_pl_points], height=400)
        + '</div><div class="pl-view" data-view="orb" hidden>'
        + build_daily_pl_chart([(d, o, 0.0) for d, o, q in daily_pl_points], height=400)
        + '</div>'
    )

    # AI filter decisions (ai_decisions.csv, written by ai_filter.py), newest
    # first. Confirmed trades are matched to that symbol's realized P&L for the
    # same day, so the AI's calls can be judged against real outcomes.
    pl_by_symbol_day = defaultdict(float)
    for t in closed_trades:
        pl_by_symbol_day[(t["symbol"], t["transaction_date"].astimezone(ET).strftime("%Y-%m-%d"))] += t["pl"]
    ai_rows_data = []
    try:
        with open("ai_decisions.csv", newline="") as f:
            ai_rows_data = list(csv.DictReader(f))
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"dashboard: could not read ai_decisions.csv ({e})")
    ai_rows_data = ai_rows_data[::-1][:100]
    today_str = datetime.now(ET).strftime("%Y-%m-%d")
    ai_today = [r for r in ai_rows_data if r.get("timestamp", "").startswith(today_str)]
    ai_confirmed_today = sum(1 for r in ai_today if r.get("action") == "CONFIRM")
    ai_vetoed_today = sum(1 for r in ai_today if r.get("action") == "VETO")
    ai_mode_now = str(getattr(bot_config, "AI_FILTER_MODE", "enforce"))
    ai_rows = ""
    for r in ai_rows_data:
        ts = r.get("timestamp", "")
        try:
            ts_dt = datetime.fromisoformat(ts)
            ts_disp = ts_dt.strftime("%Y-%m-%d %I:%M %p")
            day = ts_dt.strftime("%Y-%m-%d")
        except ValueError:
            ts_disp, day = ts, ""
        sym = r.get("symbol", "")
        action = r.get("action", "")
        act_class = "pos" if action == "CONFIRM" else "neg"
        source = r.get("source", "")
        source_label = {"ai": "AI", "fail_open": "Fallback (no AI)", "hard_limit": "Hard limit"}.get(source, source)
        if r.get("mode") == "shadow":
            source_label += " · shadow"
        outcome = pl_by_symbol_day.get((sym, day)) if action == "CONFIRM" else None
        out_class = "" if outcome is None else ("pos" if outcome >= 0 else "neg")
        reasoning = (r.get("reasoning", "") or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        ai_rows += f"""
            <tr>
              <td data-value="{ts}">{ts_disp}</td>
              <td data-value="{sym}">{sym}</td>
              <td data-value="{r.get('direction', '')}">{(r.get('direction', '') or '').upper()}</td>
              <td class="num" data-value="{raw_num(r.get('entry_price'))}">{fmt_money(r.get('entry_price'))}</td>
              <td class="{act_class}" data-value="{action}"><strong>{action}</strong></td>
              <td class="num" data-value="{raw_num(r.get('confidence')) if source == 'ai' else ''}">{r.get('confidence', '') if source == 'ai' else '—'}</td>
              <td class="num" data-value="{raw_num(r.get('size_mult'))}">x{r.get('size_mult', '')}</td>
              <td class="num" data-value="{raw_num(r.get('take_profit_r'))}">{r.get('take_profit_r', '')}R</td>
              <td data-value="{source_label}">{source_label}</td>
              <td class="num {out_class}" data-value="{raw_num(outcome)}">{fmt_money(outcome) if outcome is not None else "—"}</td>
              <td class="reason">{reasoning}</td>
            </tr>"""
    if not ai_rows:
        ai_rows = "<tr><td colspan='11' class='muted'>No AI decisions yet — they appear here as breakouts are evaluated.</td></tr>"

    # QQQ momentum strategy panel (Concretum Bands), computed with the same
    # code the live bot trades with.
    try:
        momentum_data_client = StockHistoricalDataClient(
            os.getenv("APCA_API_KEY_ID"), os.getenv("APCA_API_SECRET_KEY"))
        momentum_panel_html = momentum_panel.build_momentum_panel(
            momentum_data_client, positions or [], all_orders, float(account.equity))
    except Exception as e:
        print(f"dashboard: momentum panel failed ({e})")
        momentum_panel_html = ""

    wins = sum(1 for t in closed_trades if t["pl"] > 0)
    win_rate_text = f"{wins / len(closed_trades) * 100:.0f}%" if closed_trades else "—"

    refresh_button_html = ('<button id="refreshBtn" onclick="refreshDashboard()" title="Refresh" aria-label="Refresh">'
                           '&#8635;<span class="btn-label"> Refresh</span></button>')

    settings_button_html = (
        '<button id="settingsBtn" onclick="openSettingsModal()" '
        'aria-label="Trading bot settings">&#9881; Settings</button>'
        if SETTINGS_SAVE_ENDPOINT else ""
    )

    settings_fields_json = json.dumps(SETTINGS_FIELDS)
    current_settings_json = json.dumps(CURRENT_SETTINGS)

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="generated-at" content="{generated_epoch}">
<link rel="icon" href="favicon.svg" type="image/svg+xml">
<link rel="icon" href="favicon-32.png" sizes="32x32" type="image/png">
<link rel="apple-touch-icon" href="apple-touch-icon.png">
<meta name="theme-color" content="#4f8cff">
<title>Claude.AI Paper Day Trading</title>
<style>
  :root {{
    --bg: #0a0d14; --bg-2: #0d1119; --panel: #111621; --panel-2: #151b28; --border: #1f2637; --border-strong: #2b344a;
    --text: #e8ebf2; --muted: #8791a7; --faint: #5d667b;
    --pos: #22c55e; --neg: #f0504e; --accent: #4f8cff; --accent-soft: rgba(79, 140, 255, 0.14);
    --row-hover: rgba(255, 255, 255, 0.03); --shadow: 0 1px 2px rgba(0, 0, 0, 0.35);
    --grid: rgba(255, 255, 255, 0.06); --vwap: #f5a524; --orb: #3987e5; --qqq: #d95926;
  }}
  :root[data-theme="light"] {{
    --bg: #f3f5f9; --bg-2: #eaeef5; --panel: #ffffff; --panel-2: #f8f9fc; --border: #e3e8f0; --border-strong: #cfd6e3;
    --text: #131a29; --muted: #5a6479; --faint: #8a93a6;
    --pos: #12833f; --neg: #c62828; --accent: #1f5fe0; --accent-soft: rgba(31, 95, 224, 0.10);
    --row-hover: rgba(15, 30, 60, 0.035); --shadow: 0 1px 2px rgba(20, 30, 60, 0.06);
    --grid: rgba(15, 30, 60, 0.08); --vwap: #b86e00; --orb: #2a78d6; --qqq: #eb6834;
  }}
  * {{ box-sizing: border-box; }}
  html {{ -webkit-text-size-adjust: 100%; }}
  body {{
    margin: 0; padding: 0; background: var(--bg); color: var(--text);
    font-family: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    font-size: 14px; line-height: 1.45; -webkit-font-smoothing: antialiased;
    font-feature-settings: "tnum" 1, "cv11" 1;
    transition: background 0.15s ease, color 0.15s ease;
  }}
  .wrap {{ max-width: 1800px; width: 100%; margin: 0 auto; padding: 28px 32px 40px 32px; }}

  .topbar {{
    position: sticky; top: 0; z-index: 100;
    background: color-mix(in srgb, var(--bg) 88%, transparent);
    backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px);
    border-bottom: 1px solid var(--border);
  }}
  .topbar-inner {{
    max-width: 1800px; margin: 0 auto; padding: 14px 32px;
    display: flex; align-items: center; justify-content: space-between; gap: 16px;
  }}
  .brand {{ display: flex; align-items: center; gap: 12px; min-width: 0; }}
  .brand-mark {{
    width: 32px; height: 32px; border-radius: 8px; flex-shrink: 0;
    background: linear-gradient(135deg, var(--accent), #7c5cff);
    display: flex; align-items: center; justify-content: center; color: #fff; font-size: 16px; font-weight: 700;
  }}
  .brand h1 {{ font-size: 16px; font-weight: 650; letter-spacing: -0.01em; margin: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .brand .sub {{ color: var(--muted); font-size: 12px; margin-top: 1px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .brand > div {{ min-width: 0; }}
  .badge {{
    display: inline-flex; align-items: center; gap: 6px; font-size: 11px; font-weight: 600;
    letter-spacing: 0.06em; text-transform: uppercase; padding: 3px 9px; border-radius: 999px;
    color: var(--accent); background: var(--accent-soft); border: 1px solid color-mix(in srgb, var(--accent) 35%, transparent);
  }}
  .badge::before {{ content: ""; width: 6px; height: 6px; border-radius: 50%; background: var(--accent); }}
  .pagetabs {{ display: flex; gap: 4px; background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 3px; flex-shrink: 0; }}
  .pagetabs a {{ padding: 5px 12px; border-radius: 6px; color: var(--muted); text-decoration: none; font-weight: 550; font-size: 13px; white-space: nowrap; }}
  .pagetabs a.on {{ background: var(--accent-soft); color: var(--accent); }}
  .pagetabs a:not(.on):hover {{ color: var(--text); }}
  #topActions {{ display: flex; gap: 8px; align-items: center; flex-shrink: 0; }}
  #topActions button, #refreshBtn {{
    background: var(--panel); color: var(--text); border: 1px solid var(--border-strong);
    border-radius: 8px; padding: 7px 13px; font-size: 13px; font-weight: 500; font-family: inherit; cursor: pointer;
    transition: border-color 0.12s ease, background 0.12s ease; white-space: nowrap;
  }}
  #topActions button:hover, #refreshBtn:hover {{ border-color: var(--accent); background: var(--panel-2); }}

  .updated {{
    color: var(--muted); font-size: 12.5px; margin-right: 4px;
    display: flex; align-items: center; gap: 6px; white-space: nowrap; min-width: 0;
  }}
  .updated #lastUpdated {{ color: var(--text); font-weight: 500; }}
  .updated {{ position: relative; }}
  /* Refresh messages float just under the header so they never squeeze it. */
  #refreshStatus {{
    position: absolute; top: calc(100% + 12px); right: 0; z-index: 5;
    width: max-content; max-width: 280px; white-space: normal;
    background: var(--panel-2); color: var(--text); border: 1px solid var(--border-strong);
    border-radius: 8px; padding: 6px 10px; font-size: 12px; box-shadow: 0 4px 14px rgba(0, 0, 0, 0.25);
  }}
  #refreshStatus:empty {{ display: none; }}
  @media (max-width: 1000px) {{ .updated .upd-label {{ display: none; }} }}

  .cards {{ display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 22px; }}
  .cards .card {{ flex: 1 1 0; min-width: min-content; }}
  .card {{
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 14px 14px;
    box-shadow: var(--shadow); position: relative; overflow: hidden;
  }}
  .card::before {{ content: ""; position: absolute; left: 0; top: 0; bottom: 0; width: 3px; background: var(--border-strong); }}
  .card.primary::before {{ background: var(--accent); }}
  .card.pos-card::before {{ background: var(--pos); }}
  .card.neg-card::before {{ background: var(--neg); }}
  .card .label {{ white-space: nowrap; color: var(--muted); font-size: 10.5px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 8px; }}
  .card .value {{ white-space: nowrap; font-size: 20px; font-weight: 650; letter-spacing: -0.02em; line-height: 1.1; }}

  .panel {{
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    padding: 20px 22px 22px 22px; margin-bottom: 20px; box-shadow: var(--shadow);
  }}
  /* QQQ momentum chart (left half) beside Daily P&L (right half) on wide
     screens; stacked, momentum first, on narrower ones. */
  .chart-row {{ display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 20px; align-items: stretch; margin-bottom: 20px; }}
  .chart-row.single {{ grid-template-columns: minmax(0, 1fr); }}
  .chart-row > .panel {{ margin-bottom: 0; min-width: 0; display: flex; flex-direction: column; }}
  /* Side by side, both panels are the same height; the P&L chart fills its panel. */
  .chart-row .pl-panel .chart-wrap {{ flex: 1; display: flex; align-items: center; }}
  .chart-row .pl-panel .chart-wrap > svg {{ width: 100%; }}
  .chart-row .mom-wrap {{ min-width: 0; }}
  @media (max-width: 1100px) {{
    .chart-row {{ grid-template-columns: minmax(0, 1fr); }}
    .chart-row .mom-wrap {{ min-width: 620px; }}
  }}
  .panel-head {{ display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: 16px; }}
  .panel-head h2 {{ margin: 0; }}
  .stats-note {{ font-size: 12.5px; margin-right: auto; }}
  .dl-btn {{
    background: var(--panel); color: var(--text); border: 1px solid var(--border-strong); border-radius: 8px;
    padding: 7px 12px; font-size: 13px; font-weight: 500; font-family: inherit; cursor: pointer; white-space: nowrap;
  }}
  .dl-btn:hover {{ border-color: var(--accent); background: var(--panel-2); }}
  .panel-head .symbol-search + .dl-btn {{ margin-left: 0; }}
  .symbol-search {{
    width: 320px; max-width: 100%; margin-left: auto;
    background: var(--bg); color: var(--text); border: 1px solid var(--border-strong); border-radius: 8px;
    padding: 7px 12px; font-size: 13px; font-family: inherit;
    transition: border-color 0.12s ease, box-shadow 0.12s ease;
  }}
  .symbol-search::placeholder {{ color: var(--faint); }}
  .date-filter {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 13px; color: var(--muted); }}
  .date-filter select, .date-filter input {{
    background: var(--bg); color: var(--text); border: 1px solid var(--border-strong); border-radius: 8px;
    padding: 6px 8px; font-size: 13px; font-family: inherit; color-scheme: light dark;
  }}
  .date-filter select:focus, .date-filter input:focus {{ outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-soft); }}
  .date-filter label {{ display: inline-flex; align-items: center; gap: 6px; }}
  .stats-range {{ font-size: 12.5px; margin: -8px 0 18px; }}
  .symbol-search:focus {{ outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-soft); }}
  tr.no-match td {{ color: var(--muted); padding: 18px 8px; }}
  td.act-open {{ color: var(--accent); white-space: nowrap; }}
  td.act-close {{ font-weight: 600; white-space: nowrap; }}
  .pl-note {{ font-size: 11.5px; font-weight: 400; }}
  .orders-help {{ font-size: 12.5px; }}
  td.reason {{ text-align: left; color: var(--muted); font-size: 12.5px; min-width: 260px; }}
  .ai-summary {{ font-size: 12.5px; }}
  .panel h2 {{
    font-size: 13px; font-weight: 650; margin: 0 0 16px 0; color: var(--text);
    text-transform: uppercase; letter-spacing: 0.07em; display: flex; align-items: center; gap: 10px;
  }}
  .panel h2::before {{ content: ""; width: 3px; height: 14px; border-radius: 2px; background: var(--accent); }}
  .table-scroll {{ overflow-x: auto; margin: 0 -4px; padding: 0 4px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; table-layout: auto; font-variant-numeric: tabular-nums; }}
  th {{
    text-align: center; color: var(--muted); font-weight: 600; font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em;
    padding: 10px 8px; border-bottom: 1px solid var(--border-strong); background: var(--panel-2);
    white-space: normal; word-wrap: break-word; overflow-wrap: break-word; line-height: 1.3; vertical-align: bottom;
  }}
  th:first-child {{ border-top-left-radius: 8px; }}
  th:last-child {{ border-top-right-radius: 8px; }}
  th.sortable {{ cursor: pointer; user-select: none; }}
  th.sortable:hover {{ color: var(--text); }}
  th.sortable::after {{ content: "⇅"; color: var(--faint); margin-left: 4px; font-size: 10px; }}
  th.sortable[data-dir="asc"]::after {{ content: "▲"; color: var(--accent); }}
  th.sortable[data-dir="desc"]::after {{ content: "▼"; color: var(--accent); }}
  td {{ padding: 10px 8px; border-bottom: 1px solid var(--border); white-space: normal; word-wrap: break-word; overflow-wrap: break-word; text-align: center; }}
  tbody tr:not(.totals-row):hover td {{ background: var(--row-hover); }}
  tbody tr:last-child td {{ border-bottom: none; }}
  .totals-row td {{ font-weight: 650; background: var(--panel-2); border-top: 1px solid var(--border-strong); border-bottom: none; }}
  .pos {{ color: var(--pos); }}
  .neg {{ color: var(--neg); }}
  .muted {{ color: var(--muted); }}
  .pl-chart {{ width: 100%; height: auto; max-height: 320px; display: block; }}
  .chart-wrap {{ position: relative; }}
  /* Daily P&L bars, split by strategy (validated pair: blue / orange). */
  .pl-bar {{ cursor: pointer; fill: transparent; }}
  .pl-seg {{ stroke: var(--panel); stroke-width: 1; }}
  .pl-seg.orb, .pop-key.orb, .pl-key.orb {{ fill: var(--orb); background: var(--orb); }}
  .pl-seg.qqq, .pop-key.qqq, .pl-key.qqq {{ fill: var(--qqq); background: var(--qqq); }}
  .pl-day:hover .pl-seg {{ opacity: 0.75; }}
  .pl-net {{ stroke: var(--text); stroke-width: 2; stroke-linecap: round; pointer-events: none; }}
  .pl-legend {{ display: flex; flex-wrap: wrap; gap: 6px 14px; font-size: 12px; color: var(--muted); margin: -4px 0 8px 0; }}
  .pl-legend span {{ display: inline-flex; align-items: center; gap: 6px; }}
  .pl-key {{ width: 10px; height: 10px; border-radius: 2px; display: inline-block; }}
  .pl-pick {{ display: inline-flex; align-items: center; gap: 6px; cursor: pointer; user-select: none; }}
  .pl-pick input {{ margin: 0; cursor: pointer; }}
  .pl-view[hidden] {{ display: none; }}
  .pl-view {{ width: 100%; }}
  .pl-key.net {{ width: 12px; height: 2px; background: var(--text); border-radius: 1px; }}
  .card.has-pop {{ cursor: help; }}
  .card-pop {{ display: none; }}
  #cardPop {{
    position: fixed; display: none; z-index: 50; pointer-events: none; min-width: 280px; max-width: 380px;
    background: var(--panel-2); border: 1px solid var(--border-strong); border-radius: 10px;
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.3); padding: 10px 12px; font-size: 12.5px; color: var(--text);
  }}
  #cardPop table {{ width: 100%; border-collapse: collapse; }}
  #cardPop td {{ padding: 4px 0; border: none; white-space: nowrap; text-align: left; background: none; }}
  #cardPop td.num {{ text-align: right; padding-left: 16px; font-variant-numeric: tabular-nums; font-weight: 600; }}
  #cardPop td.pop-pct {{ color: var(--muted); font-weight: 500; padding-left: 12px; }}
  #cardPop .pop-total td {{ border-top: 1px solid var(--border-strong); font-weight: 650; padding-top: 6px; }}
  #cardPop .pop-key {{ width: 10px; height: 10px; border-radius: 2px; display: inline-block; margin-right: 8px; vertical-align: -1px; }}
  #cardPop .pop-note {{ color: var(--muted); font-size: 11.5px; margin-top: 6px; line-height: 1.4; white-space: normal; }}
  .pl-grid {{ stroke: var(--grid); stroke-width: 1; }}
  .pl-zero {{ stroke: var(--border-strong); stroke-width: 1.2; }}
  .pl-axis {{ fill: var(--muted); font-size: 10.5px; }}
  .pl-tooltip {{
    position: absolute; display: none; pointer-events: none;
    background: var(--panel-2); border: 1px solid var(--border-strong); border-radius: 8px;
    box-shadow: 0 6px 20px rgba(0, 0, 0, 0.3);
    padding: 7px 11px; font-size: 12px; font-weight: 500; color: var(--text); white-space: pre; line-height: 1.5;
    transform: translate(-50%, -100%); margin-top: -10px; z-index: 10;
  }}
  .disclaimer {{ color: var(--faint); font-size: 12px; margin-top: 28px; line-height: 1.6; text-align: center; border-top: 1px solid var(--border); padding-top: 18px; }}
  .filters {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }}
  .filter-chip {{
    display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; color: var(--muted); cursor: pointer;
    padding: 5px 11px; border: 1px solid var(--border-strong); border-radius: 999px; background: var(--panel-2);
    transition: border-color 0.12s ease, color 0.12s ease;
  }}
  .filter-chip:hover {{ border-color: var(--accent); color: var(--text); }}
  .filter-chip input {{ accent-color: var(--accent); cursor: pointer; margin: 0; }}

  .modal-overlay {{
    position: fixed; inset: 0; background: rgba(0, 0, 0, 0.55); z-index: 200;
    display: flex; align-items: flex-start; justify-content: center;
    padding: 60px 16px 0 16px; overflow-y: auto;
  }}
  .modal {{
    background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
    max-width: 640px; width: 100%; padding: 20px 20px 0 20px; margin-bottom: 40px; box-shadow: 0 8px 30px rgba(0, 0, 0, 0.4);
  }}
  .modal-header {{ display: flex; align-items: center; justify-content: space-between; margin-bottom: 4px; }}
  .modal-header h2 {{ font-size: 17px; margin: 0; }}
  .modal-close {{
    background: none; border: none; color: var(--muted); font-size: 22px; line-height: 1;
    cursor: pointer; padding: 4px 8px;
  }}
  .modal-close:hover {{ color: var(--text); }}
  .settings-subtitle {{ color: var(--muted); font-size: 12px; margin: 0 0 16px 0; line-height: 1.5; }}
  .settings-status {{ font-size: 13px; font-weight: 500; padding: 9px 12px; border-radius: 8px; display: none; }}
  .settings-status.ok, .settings-status.err, .settings-status.info {{ display: block; }}
  .settings-status.info {{ color: var(--muted); background: var(--panel-2); border: 1px solid var(--border); }}
  .settings-status.ok {{ color: var(--pos); background: color-mix(in srgb, var(--pos) 12%, transparent); border: 1px solid color-mix(in srgb, var(--pos) 40%, transparent); }}
  .settings-status.err {{ color: var(--neg); background: color-mix(in srgb, var(--neg) 12%, transparent); border: 1px solid color-mix(in srgb, var(--neg) 40%, transparent); }}
  .settings-group {{ margin-bottom: 18px; }}
  .settings-group h3 {{
    font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted);
    margin: 0 0 8px 0; border-bottom: 1px solid var(--border); padding-bottom: 6px;
  }}
  .settings-row {{
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 7px 0;
  }}
  .settings-row label {{ font-size: 13px; }}
  .settings-row .settings-hint {{ display: block; color: var(--muted); font-size: 11px; margin-top: 2px; }}
  .settings-info {{ display: inline-block; margin-left: 5px; cursor: help; color: var(--muted); font-size: 13px; }}
  .settings-row .settings-control {{ display: flex; align-items: center; gap: 6px; flex-shrink: 0; }}
  .settings-row input[type="text"], .settings-row input[type="number"], .settings-row input[type="time"], .settings-row select {{
    background: var(--bg); color: var(--text); border: 1px solid var(--border); border-radius: 6px;
    padding: 5px 8px; font-size: 13px; width: 120px;
  }}
  .settings-row input[type="checkbox"] {{ accent-color: var(--accent); width: 16px; height: 16px; cursor: pointer; }}
  .settings-row .suffix {{ color: var(--muted); font-size: 12px; }}
  #settingsWatchlist {{
    width: 100%; min-height: 90px; background: var(--bg); color: var(--text);
    border: 1px solid var(--border); border-radius: 6px; padding: 8px; font-size: 12px;
    font-family: inherit; resize: vertical;
  }}
  .modal-footer {{
    display: flex; flex-direction: column; gap: 10px; margin-top: 18px; padding: 14px 0 20px 0;
    border-top: 1px solid var(--border);
    position: sticky; bottom: 0; background: var(--panel); z-index: 5;
  }}
  .modal-footer-row {{ display: flex; align-items: center; gap: 10px; }}
  #settingsToken {{
    flex: 1; background: var(--bg); color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 7px 10px; font-size: 13px;
  }}
  #settingsSaveBtn {{
    background: var(--accent); color: #fff; border: none; border-radius: 6px;
    padding: 8px 16px; font-size: 13px; cursor: pointer; white-space: nowrap;
  }}
  #settingsSaveBtn:hover {{ opacity: 0.9; }}
  #settingsSaveBtn:disabled {{ opacity: 0.5; cursor: default; }}
  .settings-loading {{ color: var(--muted); font-size: 13px; padding: 20px 0; text-align: center; }}

  #refreshBtn:disabled {{ opacity: 0.5; cursor: default; }}

  @media (max-width: 720px) {{
    .wrap {{ padding: 16px 12px 28px 12px; }}
    .topbar-inner {{ padding: 10px 12px; flex-wrap: wrap; row-gap: 8px; }}
    .pagetabs {{ order: 3; width: 100%; }}
    .pagetabs a {{ flex: 1; text-align: center; }}
    .brand .sub, #topActions .badge {{ display: none; }}
    .cards .card:last-child:nth-child(odd) {{ grid-column: span 2; }}
    .brand-mark {{ width: 28px; height: 28px; font-size: 14px; }}
    .brand h1 {{ font-size: 14px; }}
    #topActions button {{ padding: 6px 10px; font-size: 12px; }}
    #topActions {{ gap: 6px; flex-shrink: 0; }}
    #refreshBtn .btn-label {{ display: none; }}
    .modal-overlay {{ padding: 20px 10px 0 10px; }}
    .settings-row {{ flex-wrap: wrap; }}
    .cards {{ display: grid; grid-template-columns: repeat(2, 1fr); gap: 10px; margin-bottom: 16px; }}
    .card {{ padding: 13px 14px; }}
    .card .value {{ font-size: 19px; }}
    .panel {{ padding: 14px 12px; margin-bottom: 14px; }}
    .symbol-search {{ width: 100%; margin-left: 0; }}
    table {{ font-size: 12px; }}
    th, td {{ padding: 8px 7px; }}
    .updated {{ gap: 4px; font-size: 11px; margin-right: 0; }}
    .updated .upd-date, .updated .upd-live {{ display: none; }}
    #refreshStatus {{ right: auto; left: -40px; max-width: 240px; }}
  }}
{momentum_panel.PANEL_CSS}
</style>
</head>
<body>
  <header class="topbar"><div class="topbar-inner">
    <div class="brand">
      <div class="brand-mark">&#9650;</div>
      <div>
        <h1>Claude.AI Paper Day Trading</h1>
        <div class="sub">Opening Range Breakout &middot; Alpaca paper account</div>
      </div>
    </div>
    <nav class="pagetabs" aria-label="Dashboards"><a class="on" href="index.html">Day Trading</a><a href="spreads.html">Credit Spreads</a></nav>
    <div id="topActions">
      <div class="updated" id="updatedInfo" title="Last updated {generated_at}">
        <span class="upd-label">Last updated</span> <span id="lastUpdated">{generated_at_html}</span>
        <span id="refreshStatus" class="muted"></span>
      </div>
      {refresh_button_html}
      <span class="badge">Paper</span>
      {settings_button_html}
      <button id="themeToggleBtn" onclick="toggleTheme()" aria-label="Toggle dark/light theme">&#9728; Light</button>
    </div>
  </div></header>

  <div id="settingsModal" class="modal-overlay" style="display:none;" onclick="if (event.target === this) closeSettingsModal();">
    <div class="modal">
      <div class="modal-header">
        <h2>Trading Bot Settings</h2>
        <button class="modal-close" onclick="closeSettingsModal()" aria-label="Close">&times;</button>
      </div>
      <p class="settings-subtitle">
        Changes save to settings.json in the repo (not this browser), so every browser sees the
        same values. live_bot.py and strategy.py pick them up on their next run/poll — usually within
        a few minutes, not immediately mid-session.
      </p>
      <div class="modal-body" id="settingsBody">
        <div class="settings-loading">Loading current settings…</div>
      </div>
      <div class="modal-footer">
        <div id="settingsStatus" class="settings-status" role="status" aria-live="polite"></div>
        <div class="modal-footer-row">
          <input type="password" id="settingsToken" placeholder="Passcode to save" autocomplete="off">
          <button id="settingsSaveBtn" onclick="saveSettings()">Save Changes</button>
        </div>
      </div>
    </div>
  </div>

  <div class="wrap">

    <div id="cardPop" role="tooltip"></div>
    <div class="chart-row{'' if momentum_panel_html else ' single'}">
    {momentum_panel_html}

    <div class="panel pl-panel">
      <h2>Daily Profit / (Loss)</h2>
      <div class="pl-legend"><label class="pl-pick"><input type="checkbox" id="plShowQqq"><i class="pl-key qqq"></i>QQQ momentum</label><label class="pl-pick"><input type="checkbox" id="plShowOrb"><i class="pl-key orb"></i>Day trading</label><span class="pl-net-key"><i class="pl-key net"></i>Net for the day (when one gained and one lost)</span></div>
      <div class="chart-wrap">
        {daily_pl_chart_html}
        <div id="plTooltip" class="pl-tooltip"></div>
      </div>
    </div>
    </div>

    <div class="cards">
      <div class="card primary" id="equityCard"><div class="label">Equity</div><div class="value">{fmt_money(account.equity)}</div></div>
      <div class="card" id="cashCard"><div class="label">Cash</div><div class="value">{fmt_money(account.cash)}</div></div>
      <div class="card" id="buyingPowerCard"><div class="label">Buying Power</div><div class="value">{fmt_money(account.buying_power)}</div></div>
      <div class="card" id="openPositionsCard"><div class="label">Open Positions</div><div class="value">{len(positions)}</div></div>
      {realized_card}
      {avg_daily_card}
      {est_annual_card}
      <div class="card" id="winRateCard"><div class="label">Win Rate</div><div class="value">{win_rate_text}</div></div>
      <div class="card" id="closedTradesCard"><div class="label">Closed Trades</div><div class="value">{len(closed_trades)}</div></div>
    </div>
    <div class="muted stats-range" id="statsRange">Realized P&amp;L, Avg. Daily Profit, Est. Annual Realized P&amp;L, Win Rate and Closed Trades: all trades since {STATS_START_DATE}</div>

    <div class="panel">
      <div class="panel-head">
        <h2>Income by Day</h2>
        <span class="muted stats-note" title="The first trading day (Sep 22) sized trades off the whole account by mistake, so it is left out of the trading stats. Account balances still include it.">Trading stats start Sep 23, 2026</span>
        {daily_filter}
        <button type="button" class="dl-btn" onclick="downloadTableCsv('dailyTable', 'income-by-day')" title="Download this table as a CSV file that opens in Excel">&#8681; Download Table</button>
      </div>
      <div class="table-scroll">
      <table id="dailyTable">
        <thead><tr>
          <th class="sortable" onclick="sortTable('dailyTable',0,'text')">Transaction Date</th>
          <th class="sortable num" onclick="sortTable('dailyTable',1,'num')">Total # of Trades</th>
          <th class="sortable num" onclick="sortTable('dailyTable',2,'num')">Total Cost Basis</th>
          <th class="sortable num" onclick="sortTable('dailyTable',3,'num')">Total Sold Cost</th>
          <th class="sortable num" onclick="sortTable('dailyTable',4,'num')">Profit / (Loss)</th>
          <th class="sortable num" onclick="sortTable('dailyTable',5,'num')">Gain %</th>
        </tr></thead>
        <tbody>{daily_rows}</tbody>
      </table>
      </div>
    </div>

    <div class="panel">
      <h2>Current Open Orders</h2>
      <div class="table-scroll">
      <table id="openOrdersTable">
        <thead><tr>
          <th class="sortable" onclick="sortTable('openOrdersTable',0,'text')">Submitted</th>
          <th class="sortable" onclick="sortTable('openOrdersTable',1,'text')">Symbol</th>
          <th class="sortable" onclick="sortTable('openOrdersTable',2,'text')">Company Name</th>
          <th class="sortable" onclick="sortTable('openOrdersTable',3,'text')">Side</th>
          <th class="sortable num" onclick="sortTable('openOrdersTable',4,'num')"># of Shares</th>
          <th class="sortable" onclick="sortTable('openOrdersTable',5,'text')">Status</th>
          <th class="sortable num" onclick="sortTable('openOrdersTable',6,'num')">Current Stock Price</th>
          <th class="sortable num" onclick="sortTable('openOrdersTable',7,'num')">Current Profit / (Loss)</th>
          <th class="sortable num" onclick="sortTable('openOrdersTable',8,'num')">Purchase Price</th>
          <th class="sortable num" onclick="sortTable('openOrdersTable',9,'num')">Current - Purchase Price</th>
          <th class="sortable num" onclick="sortTable('openOrdersTable',10,'num')">Limit Order Price</th>
          <th class="sortable num" onclick="sortTable('openOrdersTable',11,'num')">Limit - Purchase Price</th>
          <th class="sortable num" onclick="sortTable('openOrdersTable',12,'num')">Projected Profit / (Loss)</th>
          <th class="sortable num" onclick="sortTable('openOrdersTable',13,'num')">Projected % Profit / (Loss)</th>
          <th class="sortable num" onclick="sortTable('openOrdersTable',14,'num')">Stop Sell Price</th>
          <th class="sortable num" onclick="sortTable('openOrdersTable',15,'num')">Projected Stop Loss</th>
          <th class="sortable num" onclick="sortTable('openOrdersTable',16,'num')">Projected % Stop Loss</th>
        </tr></thead>
        <tbody>{open_orders_rows}</tbody>
      </table>
      </div>
    </div>

    <div class="panel">
      <h2>Open Positions</h2>
      <div class="table-scroll">
      <table id="positionsTable">
        <thead><tr>
          <th class="sortable" onclick="sortTable('positionsTable',0,'text')">Symbol</th>
          <th class="sortable" onclick="sortTable('positionsTable',1,'text')">Company Name</th>
          <th class="sortable num" onclick="sortTable('positionsTable',2,'num')"># of Shares</th>
          <th class="sortable num" onclick="sortTable('positionsTable',3,'num')">Last Price</th>
          <th class="sortable num" onclick="sortTable('positionsTable',4,'num')">Purchase Price</th>
          <th class="sortable num" onclick="sortTable('positionsTable',5,'num')">Cost Basis</th>
          <th class="sortable num" onclick="sortTable('positionsTable',6,'num')">Mkt Value</th>
          <th class="sortable num" onclick="sortTable('positionsTable',7,'num')">Profit / (Loss)</th>
          <th class="sortable num" onclick="sortTable('positionsTable',8,'num')">Gain %</th>
          <th class="sortable num" onclick="sortTable('positionsTable',9,'num')">Daily Price Change</th>
          <th class="sortable num" onclick="sortTable('positionsTable',10,'num')">Daily % Change</th>
          <th class="sortable num" onclick="sortTable('positionsTable',11,'num')">Today's Change</th>
        </tr></thead>
        <tbody>{positions_rows}</tbody>
      </table>
      </div>
    </div>

    <div class="panel">
      <div class="panel-head">
        <h2>Recent Orders (last 50)</h2>
        <span class="muted orders-help">A closing order shows the profit or loss it locked in; an open position shows its profit or loss so far.</span>
        <input type="search" id="ordersSearch" class="symbol-search" placeholder="Search symbols or dates, e.g. AAPL, 2026-09-28"
               aria-label="Filter recent orders by stock symbol or submitted date" autocomplete="off" spellcheck="false" oninput="filterOrders()">
      </div>
      <div class="filters">{status_filters_html}</div>
      <div class="table-scroll">
      <table id="ordersTable">
        <thead><tr>
          <th class="sortable" onclick="sortTable('ordersTable',0,'text')">Submitted</th>
          <th class="sortable" onclick="sortTable('ordersTable',1,'text')">Symbol</th>
          <th class="sortable" onclick="sortTable('ordersTable',2,'text')">Company Name</th>
          <th class="sortable" onclick="sortTable('ordersTable',3,'text')">Action</th>
          <th class="sortable num" onclick="sortTable('ordersTable',4,'num')"># of Shares</th>
          <th class="sortable" onclick="sortTable('ordersTable',5,'text')">Status</th>
          <th class="sortable num" onclick="sortTable('ordersTable',6,'num')">Fill Price</th>
          <th class="sortable num" onclick="sortTable('ordersTable',7,'num')" title="For a closing order: the price the position was opened at">Entry Price</th>
          <th class="sortable num" onclick="sortTable('ordersTable',8,'num')" title="Closing orders: profit/loss locked in. Open positions: profit/loss so far at the last price.">Profit / (Loss)</th>
          <th class="sortable num" onclick="sortTable('ordersTable',9,'num')">Gain %</th>
          <th class="sortable num" onclick="sortTable('ordersTable',10,'num')">Last Price</th>
        </tr></thead>
        <tbody>{orders_rows}</tbody>
      </table>
      </div>
    </div>

    <div class="panel">
      <div class="panel-head">
        <h2>QQQ Momentum Strategy &mdash; Concretum Bands - Closed Orders</h2>
        {qqq_closed_filter}
        <input type="search" id="qqqClosedSearch" class="symbol-search" placeholder="Search dates, e.g. 2026-10-16"
               aria-label="Filter QQQ momentum closed orders by transaction date" autocomplete="off" spellcheck="false" oninput="filterClosed('qqqClosedTable', 'qqqClosedSearch')">
        <button type="button" class="dl-btn" onclick="downloadTableCsv('qqqClosedTable', 'qqq-momentum-closed-orders')" title="Download the rows shown as a CSV file that opens in Excel">&#8681; Download Table</button>
      </div>
      <div class="table-scroll">
      <table id="qqqClosedTable">
        <thead><tr>
          <th class="sortable" onclick="sortTable('qqqClosedTable',0,'text')">Transaction Date</th>
          <th class="sortable" onclick="sortTable('qqqClosedTable',1,'text')">Symbol</th>
          <th class="sortable" onclick="sortTable('qqqClosedTable',2,'text')">Company Name</th>
          <th class="sortable num" onclick="sortTable('qqqClosedTable',3,'num')"># of Shares</th>
          <th class="sortable num" onclick="sortTable('qqqClosedTable',4,'num')">Purchase Price</th>
          <th class="sortable num" onclick="sortTable('qqqClosedTable',5,'num')">Sell Price</th>
          <th class="sortable num" onclick="sortTable('qqqClosedTable',6,'num')">Profit / (Loss)</th>
          <th class="sortable num" onclick="sortTable('qqqClosedTable',7,'num')">% Gain / Loss</th>
        </tr></thead>
        <tbody>{qqq_closed_rows}</tbody>
      </table>
      </div>
    </div>

    <div class="panel">
      <div class="panel-head">
        <h2>Closed Orders</h2>
        {closed_filter}
        <input type="search" id="closedSearch" class="symbol-search" placeholder="Search symbols or dates, e.g. AAPL, 2026-09-28"
               aria-label="Filter closed orders by stock symbol or transaction date" autocomplete="off" spellcheck="false" oninput="filterClosed('closedTable', 'closedSearch')">
        <button type="button" class="dl-btn" onclick="downloadTableCsv('closedTable', 'closed-orders')" title="Download the rows shown as a CSV file that opens in Excel">&#8681; Download Table</button>
      </div>
      <div class="table-scroll">
      <table id="closedTable">
        <thead><tr>
          <th class="sortable" onclick="sortTable('closedTable',0,'text')">Transaction Date</th>
          <th class="sortable" onclick="sortTable('closedTable',1,'text')">Symbol</th>
          <th class="sortable" onclick="sortTable('closedTable',2,'text')">Company Name</th>
          <th class="sortable num" onclick="sortTable('closedTable',3,'num')"># of Shares</th>
          <th class="sortable num" onclick="sortTable('closedTable',4,'num')">Purchase Price</th>
          <th class="sortable num" onclick="sortTable('closedTable',5,'num')">Sell Price</th>
          <th class="sortable num" onclick="sortTable('closedTable',6,'num')">Profit / (Loss)</th>
          <th class="sortable num" onclick="sortTable('closedTable',7,'num')">% Gain / Loss</th>
        </tr></thead>
        <tbody>{closed_rows}</tbody>
      </table>
      </div>
    </div>

    <div class="panel">
      <div class="panel-head">
        <h2>AI Trade Filter Decisions</h2>
        <span class="muted ai-summary">Mode: <strong>{ai_mode_now}</strong> &middot; Today: {ai_confirmed_today} confirmed, {ai_vetoed_today} vetoed</span>
      </div>
      <div class="table-scroll">
      <table id="aiTable">
        <thead><tr>
          <th class="sortable" onclick="sortTable('aiTable',0,'text')">Time</th>
          <th class="sortable" onclick="sortTable('aiTable',1,'text')">Symbol</th>
          <th class="sortable" onclick="sortTable('aiTable',2,'text')">Side</th>
          <th class="sortable num" onclick="sortTable('aiTable',3,'num')">Entry</th>
          <th class="sortable" onclick="sortTable('aiTable',4,'text')">Decision</th>
          <th class="sortable num" onclick="sortTable('aiTable',5,'num')">Confidence</th>
          <th class="sortable num" onclick="sortTable('aiTable',6,'num')">Size</th>
          <th class="sortable num" onclick="sortTable('aiTable',7,'num')">Target</th>
          <th class="sortable" onclick="sortTable('aiTable',8,'text')">Source</th>
          <th class="sortable num" onclick="sortTable('aiTable',9,'num')">Realized P&amp;L (day)</th>
          <th>Reasoning</th>
        </tr></thead>
        <tbody>{ai_rows}</tbody>
      </table>
      </div>
    </div>

    <div class="disclaimer">
      This is a PAPER TRADING account — no real money is involved. This dashboard
      is regenerated automatically after each trading session and reflects data
      from Alpaca's paper trading API only.
    </div>
  </div>

  <script>
    function sortTable(tableId, colIdx, type) {{
      const table = document.getElementById(tableId);
      const tbody = table.tBodies[0];
      const rows = Array.from(tbody.querySelectorAll('tr:not(.totals-row):not(.no-match)'));
      if (rows.length < 2) return;
      const headerRow = table.tHead.rows[0];
      const th = headerRow.cells[colIdx];
      const asc = th.getAttribute('data-dir') !== 'asc';
      Array.from(headerRow.cells).forEach(c => c.removeAttribute('data-dir'));
      th.setAttribute('data-dir', asc ? 'asc' : 'desc');

      rows.sort((a, b) => {{
        const aCell = a.cells[colIdx], bCell = b.cells[colIdx];
        const av = aCell.getAttribute('data-value') ?? aCell.textContent.trim();
        const bv = bCell.getAttribute('data-value') ?? bCell.textContent.trim();
        let cmp;
        if (type === 'num') {{
          const an = av === '' ? -Infinity : parseFloat(av);
          const bn = bv === '' ? -Infinity : parseFloat(bv);
          cmp = an - bn;
        }} else {{
          cmp = av.localeCompare(bv);
        }}
        return asc ? cmp : -cmp;
      }});

      rows.forEach(r => tbody.appendChild(r));
      const noMatchRow = tbody.querySelector('tr.no-match');
      if (noMatchRow) tbody.appendChild(noMatchRow);
      // keep the totals row (if any) pinned at the bottom
      const totalsRow = tbody.querySelector('tr.totals-row');
      if (totalsRow) tbody.appendChild(totalsRow);
    }}

    // Search boxes take a comma/space separated list of stock symbols and/or
    // dates, case-insensitive. Symbols match the Symbol column exactly; dates
    // match the first column (Submitted / Transaction Date) in Eastern time.
    // Accepted date forms: 2026-09-28, 2026-09 (whole month), 2026 (whole
    // year), 09-28 or 9/28 (that day, any year), 9/28/2026. A row must match
    // one of the symbols (if any were typed) AND one of the dates (if any).
    function parseSearch(inputId) {{
      const el = document.getElementById(inputId);
      const out = {{ symbols: [], dates: [] }};
      if (!el) return out;
      el.value.split(/[\\s,]+/).map(x => x.trim()).filter(Boolean).forEach(tok => {{
        let m;
        if ((m = tok.match(/^(\\d{{4}})[-\\/](\\d{{1,2}})(?:[-\\/](\\d{{1,2}}))?$/))) {{
          out.dates.push({{ y: +m[1], m: +m[2], d: m[3] ? +m[3] : null }});
        }} else if ((m = tok.match(/^(\\d{{1,2}})[-\\/](\\d{{1,2}})[-\\/](\\d{{4}})$/))) {{
          out.dates.push({{ y: +m[3], m: +m[1], d: +m[2] }});
        }} else if ((m = tok.match(/^(\\d{{1,2}})[-\\/](\\d{{1,2}})$/))) {{
          out.dates.push({{ y: null, m: +m[1], d: +m[2] }});
        }} else if (/^\\d{{4}}$/.test(tok)) {{
          out.dates.push({{ y: +tok, m: null, d: null }});
        }} else {{
          out.symbols.push(tok.toUpperCase());
        }}
      }});
      return out;
    }}
    function rowSymbol(row) {{
      const cell = row.cells[1];
      return cell ? (cell.getAttribute('data-value') || cell.textContent.trim()).toUpperCase() : '';
    }}
    // Row's date (Eastern time) as [y, m, d]. data-value is an ISO timestamp:
    // with an ET offset when generated by the bot, in UTC after a live Refresh.
    function rowDate(row) {{
      const cell = row.cells[0];
      const raw = cell ? cell.getAttribute('data-value') : null;
      if (!raw) return null;
      const dt = new Date(raw);
      if (isNaN(dt)) return null;
      const iso = dt.toLocaleDateString('en-CA', {{ timeZone: 'America/New_York' }});  // YYYY-MM-DD
      return iso.split('-').map(Number);
    }}
    function rowMatches(row, q) {{
      if (q.symbols.length && !q.symbols.includes(rowSymbol(row))) return false;
      if (q.dates.length) {{
        const rd = rowDate(row);
        if (!rd) return false;
        const hit = q.dates.some(t => (t.y === null || t.y === rd[0]) && (t.m === null || t.m === rd[1]) && (t.d === null || t.d === rd[2]));
        if (!hit) return false;
      }}
      return true;
    }}
    function describeQuery(q) {{
      return q.symbols.concat(q.dates.length ? ['the entered date(s)'] : []).join(', ');
    }}
    function setNoMatch(tableId, show, message) {{
      const table = document.getElementById(tableId);
      const tbody = table.tBodies[0];
      const existing = tbody.querySelector('tr.no-match');
      if (existing) existing.remove();
      if (!show) return;
      const tr = document.createElement('tr');
      tr.className = 'no-match';
      const td = document.createElement('td');
      td.colSpan = table.tHead.rows[0].cells.length;
      td.textContent = message;
      tr.appendChild(td);
      const totals = tbody.querySelector('tr.totals-row');
      tbody.insertBefore(tr, totals);
    }}

    // "Download Table": the rows currently shown (search/filters applied),
    // plus the Total row, as a CSV. Number cells use their raw data-value so
    // Excel gets real numbers it can sum; a leading BOM keeps Excel on UTF-8.
    function downloadTableCsv(tableId, name) {{
      const table = document.getElementById(tableId);
      if (!table) return;
      const q = v => {{ const t = String(v ?? '').replace(/\\s+/g, ' ').trim(); return /[",\\n]/.test(t) ? '"' + t.replace(/"/g, '""') + '"' : t; }};
      const num = txt => {{ const t = txt.replace(/[$,%\\s]/g, '').replace(/^\\((.*)\\)$/, '-$1').replace(/\\u2212/g, '-'); return t !== '' && !isNaN(Number(t)) ? t : null; }};
      const header = Array.from(table.tHead.rows[0].cells).map(th => q(th.textContent.replace(/[⇅▲▼]/g, '')));
      const lines = [header.join(',')];
      Array.from(table.tBodies[0].rows).forEach(row => {{
        if (row.style.display === 'none' || row.classList.contains('no-match') || row.cells.length < 2) return;
        lines.push(Array.from(row.cells).map(td => {{
          const raw = td.getAttribute('data-value');
          if (td.classList.contains('num')) {{
            if (raw !== null && raw !== '' && !isNaN(Number(raw))) return String(Number(raw));
            const n = num(td.textContent); if (n !== null) return n;
          }}
          return q(td.textContent);
        }}).join(','));
      }});
      const blob = new Blob(['\\ufeff' + lines.join('\\r\\n')], {{ type: 'text/csv;charset=utf-8' }});
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = name + '-' + new Date().toLocaleDateString('en-CA', {{ timeZone: 'America/New_York' }}) + '.csv';
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    }}

    // Recent Orders: status checkboxes AND symbol/date search must all match.
    // A Total row under Profit / (Loss) (column index 8) adds up the profit/loss
    // LOCKED IN by the closing orders shown (open positions' paper P&L is left out).
    function filterOrders() {{
      const checked = Array.from(document.querySelectorAll('.status-filter:checked')).map(c => c.value);
      const q = parseSearch('ordersSearch');
      const table = document.getElementById('ordersTable');
      const tbody = table.tBodies[0];
      const nCols = table.tHead.rows[0].cells.length;
      const plCol = 8, actCol = 3;
      let total = 0, shown = 0, plSum = 0, plCount = 0;
      tbody.querySelectorAll('tr[data-status]').forEach(row => {{
        total++;
        const ok = checked.includes(row.getAttribute('data-status')) && rowMatches(row, q);
        row.style.display = ok ? '' : 'none';
        if (!ok) return;
        shown++;
        if (!(row.cells[actCol].getAttribute('data-value') || '').startsWith('close')) return;
        const v = parseFloat(row.cells[plCol].getAttribute('data-value'));
        if (!isNaN(v)) {{ plSum += v; plCount++; }}
      }});
      const hasQuery = q.symbols.length > 0 || q.dates.length > 0;
      setNoMatch('ordersTable', total > 0 && shown === 0,
        hasQuery ? 'No orders for ' + describeQuery(q) + ' with the selected statuses.' : 'No orders match the selected statuses.');

      let totals = tbody.querySelector('tr.totals-row');
      if (total === 0 || shown === 0) {{ if (totals) totals.remove(); return; }}
      if (!totals) {{
        totals = document.createElement('tr');
        totals.className = 'totals-row';
        for (let i = 0; i < nCols; i++) totals.appendChild(document.createElement('td'));
      }}
      totals.cells[0].textContent = 'Total realized';
      const plCell = totals.cells[plCol];
      plCell.textContent = plCount ? fmtMoneyJS(plSum) : '—';
      plCell.className = 'num ' + (plCount ? (plSum >= 0 ? 'pos' : 'neg') : '');
      tbody.appendChild(totals);
    }}

    // Date filters above Income by Day / QQQ Momentum / Closed Orders: a quick
    // range or From/To dates (Eastern-time calendar days), default Current Month.
    const DF_APPLY = {{
      dailyTable: () => filterDaily(),
      qqqClosedTable: () => filterClosed('qqqClosedTable', 'qqqClosedSearch'),
      closedTable: () => filterClosed('closedTable', 'closedSearch'),
    }};
    const dfEl = id => document.querySelector('.date-filter[data-table="' + id + '"]');
    const dfIso = d => d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
    function dfSpan(v) {{
      const [y0, m0, d0] = new Date().toLocaleDateString('en-CA', {{ timeZone: 'America/New_York' }}).split('-').map(Number);
      const t = new Date(y0, m0 - 1, d0), y = t.getFullYear(), m = t.getMonth();
      const monthsAgo = n => new Date(y, m - n, t.getDate());
      switch (v) {{
        case 'all': return [null, null];
        case 'today': return [t, t];
        case 'last7': return [new Date(y, m, t.getDate() - 6), t];
        case 'month': return [new Date(y, m, 1), new Date(y, m + 1, 0)];
        case 'prevmonth': return [new Date(y, m - 1, 1), new Date(y, m, 0)];
        case 'ytd': return [new Date(y, 0, 1), new Date(y, 11, 31)];
        case 'lastyear': return [new Date(y - 1, 0, 1), new Date(y - 1, 11, 31)];
        case 'last3m': return [monthsAgo(3), t];
        case 'last6m': return [monthsAgo(6), t];
        case 'last12m': return [monthsAgo(12), t];
      }}
      return null;
    }}
    function dfFill(id) {{
      const el = dfEl(id);
      const span = dfSpan(el.querySelector('.df-range').value);
      if (span) {{
        el.querySelector('.df-from').value = span[0] ? dfIso(span[0]) : '';
        el.querySelector('.df-to').value = span[1] ? dfIso(span[1]) : '';
      }}
    }}
    function dfRange(id) {{ dfFill(id); DF_APPLY[id](); updateStats(id); }}
    // The chosen filters are remembered in this browser (switching to the Credit
    // Spreads tab and back, a refresh or the auto-reload keep them). A quick range
    // is re-dated from today when restored; custom From/To dates are kept as is.
    const DF_KEY = 'dayDashFilters';
    function dfSave(statsId) {{
      const tables = {{}};
      Object.keys(DF_APPLY).forEach(id => {{
        const el = dfEl(id);
        if (el) tables[id] = {{ r: el.querySelector('.df-range').value, f: el.querySelector('.df-from').value, t: el.querySelector('.df-to').value }};
      }});
      try {{ localStorage.setItem(DF_KEY, JSON.stringify({{ tables, stats: statsId }})); }} catch (e) {{}}
    }}
    function dfRestore() {{
      let saved = {{}};
      try {{ saved = JSON.parse(localStorage.getItem(DF_KEY) || '{{}}') || {{}}; }} catch (e) {{}}
      Object.keys(DF_APPLY).forEach(id => {{
        const el = dfEl(id);
        if (!el) return;
        const s = (saved.tables || {{}})[id];
        const sel = el.querySelector('.df-range');
        if (s && [...sel.options].some(o => o.value === s.r)) {{
          sel.value = s.r;
          if (s.r === 'custom') {{ el.querySelector('.df-from').value = s.f || ''; el.querySelector('.df-to').value = s.t || ''; }}
        }}
        dfFill(id);
        DF_APPLY[id]();
      }});
      updateStats(saved.stats && dfEl(saved.stats) ? saved.stats : 'closedTable');
    }}
    function dfCustom(id) {{ dfEl(id).querySelector('.df-range').value = 'custom'; DF_APPLY[id](); updateStats(id); }}

    // The Realized P&L / Avg. Daily Profit / Est. Annual / Win Rate / Closed
    // Trades cards follow the date range last picked in any table's date filter.
    // They, and the account cards, also follow the QQQ momentum / Day trading
    // checkboxes on the Daily Profit / (Loss) chart.
    const STATS_TRADES = {stats_trades_json};
    const MOMENTUM_SYMBOL = {json.dumps(momentum_symbol)};
    let ACCOUNT = {account_json};  // replaced by the live Refresh
    let statsTable = 'closedTable';
    function strategyView() {{
      const q = document.getElementById('plShowQqq'), o = document.getElementById('plShowOrb');
      if (!q || !o || q.checked === o.checked) return 'both';
      return q.checked ? 'qqq' : 'orb';
    }}
    // Both strategies trade one shared account, so there is no separate balance
    // for each. With one picked, show the account as if the other had never
    // traded: take out the other's closed P&L and its open positions.
    function renderAccountCards() {{
      const view = strategyView(), a = ACCOUNT;
      const mine = isQqq => view === 'both' || (view === 'qqq') === !!isQqq;
      let equity = a.equity, cash = a.cash, bp = a.buying_power, open = 0;
      STATS_TRADES.forEach(x => {{
        if (mine(x[1])) return;
        equity -= x[2]; cash -= x[2]; bp -= x[2] * a.multiplier;
      }});
      a.positions.forEach(p => {{
        if (mine(p.symbol === MOMENTUM_SYMBOL)) {{ open++; return; }}
        const pl = p.market_value - p.cost_basis;
        equity -= pl; cash += p.cost_basis;
        bp += Math.abs(p.market_value) - pl * a.multiplier;
      }});
      const name = view === 'qqq' ? 'QQQ momentum' : 'Day trading';
      const tip = view === 'both' ? '' : "Estimate: the shared account without the other strategy's profit / (loss) since {STATS_START_DATE}";
      const set = (cid, label, text, est) => {{
        const c = document.getElementById(cid);
        c.querySelector('.label').textContent = label + (est && view !== 'both' ? ' (est.)' : '');
        c.querySelector('.value').textContent = text;
        c.title = view === 'both' ? '' : est ? tip : name + ' positions only';
      }};
      set('equityCard', 'Equity', fmtMoneyJS(equity), true);
      set('cashCard', 'Cash', fmtMoneyJS(cash), true);
      set('buyingPowerCard', 'Buying Power', fmtMoneyJS(bp), true);
      set('openPositionsCard', 'Open Positions', open, false);
    }}
    function updateStats(id) {{
      const el = dfEl(id);
      if (!el) return;
      statsTable = id;
      const view = strategyView();
      const sel = el.querySelector('.df-range');
      const from = el.querySelector('.df-from').value, to = el.querySelector('.df-to').value;
      const tr = STATS_TRADES.filter(([d]) => (!from || d >= from) && (!to || d <= to));
      const sum = f => tr.reduce((a, x) => a + (f(x) ? x[2] : 0), 0);
      const total = sum(() => true), qqq = sum(x => x[1]), orb = total - qqq;
      const nQqq = tr.filter(x => x[1]).length, nOrb = tr.length - nQqq;
      // The picked strategy's trades and P&L (all of them when both show). Avg. Daily
      // divides by every trading day, the same as the breakdown pop-up does.
      const vt = view === 'both' ? tr : tr.filter(x => !!x[1] === (view === 'qqq'));
      const vTotal = view === 'qqq' ? qqq : view === 'orb' ? orb : total;
      const days = new Set(tr.map(x => x[0])).size, wins = vt.filter(x => x[2] > 0).length;
      const period = sel.value === 'custom' ? (from || 'start') + ' to ' + (to || 'now') : sel.options[sel.selectedIndex].text;
      const cls = v => v >= 0 ? 'pos' : 'neg';
      const pop = (scale, note) => {{
        if (!days) return '';
        const cell = v => '<td class="num ' + cls(v) + '">' + fmtMoneyJS(v) + '</td><td class="num pop-pct">' +
          (Math.abs(total) > 0.005 ? (v / total * 100).toFixed(1) + '%' : '—') + '</td>';
        return '<div class="card-pop"><table>' +
          '<tr><td><span class="pop-key qqq"></span>QQQ momentum</td>' + cell(qqq * scale) + '</tr>' +
          '<tr><td><span class="pop-key orb"></span>Day trading</td>' + cell(orb * scale) + '</tr>' +
          '<tr class="pop-total"><td>Total</td>' + cell(total * scale) + '</tr></table><div class="pop-note">' + note + '</div></div>';
      }};
      const plCard = (cid, label, v, scale, note) => {{
        const c = document.getElementById(cid);
        if (!c) return;
        c.classList.remove('pos-card', 'neg-card');
        if (v !== null) c.classList.add(v >= 0 ? 'pos-card' : 'neg-card');
        c.innerHTML = '<div class="label">' + label + '</div><div class="value ' + (v === null ? '' : cls(v)) + '">' +
          (v === null ? '—' : fmtMoneyJS(v)) + '</div>' + pop(scale, note);
      }};
      const avg = days ? vTotal / days : null;
      plCard('realizedCard', 'Realized P&amp;L', vTotal, 1,
        nQqq + ' QQQ momentum and ' + nOrb + ' day trading closed trades (' + period + ')');
      plCard('avgDailyCard', 'Avg. Daily Profit', avg, days ? 1 / days : 0,
        "Each strategy's realized P&amp;L divided by the " + days + ' trading days with closed trades (' + period + ')');
      plCard('estAnnualCard', 'Est. Annual Realized P&amp;L', avg === null ? null : avg * 252, days ? 252 / days : 0,
        'Avg. Daily Profit x 252 trading days a year (' + period + ')');
      document.querySelector('#winRateCard .value').textContent = vt.length ? Math.round(wins / vt.length * 100) + '%' : '—';
      document.querySelector('#closedTradesCard .value').textContent = vt.length;
      dfSave(id);
      document.getElementById('statsRange').textContent =
        (view === 'qqq' ? 'QQQ momentum only. ' : view === 'orb' ? 'Day trading only. ' : '') +
        'Realized P&L, Avg. Daily Profit, Est. Annual Realized P&L, Win Rate and Closed Trades: ' + period +
        (sel.value === 'custom' ? '' : from || to ? ' (' + (from || 'start') + ' to ' + (to || 'now') + ')' : ', all trades since {STATS_START_DATE}');
    }}
    // Reset: back to Current Month, and clear the table's search box.
    const DF_SEARCH = {{ qqqClosedTable: 'qqqClosedSearch', closedTable: 'closedSearch' }};
    function dfReset(id) {{
      if (DF_SEARCH[id]) document.getElementById(DF_SEARCH[id]).value = '';
      dfEl(id).querySelector('.df-range').value = 'month';
      dfRange(id);
    }}
    // Is the row's date (first column) inside the table's From/To range?
    function dfInRange(tableId, row) {{
      const el = dfEl(tableId);
      if (!el) return true;
      const from = el.querySelector('.df-from').value, to = el.querySelector('.df-to').value;
      const raw = row.cells[0].getAttribute('data-value') || '';
      const rd = raw.length === 10 ? raw : (rowDate(row) || []).map((n, i) => i ? String(n).padStart(2, '0') : n).join('-');
      return (!from || rd >= from) && (!to || rd <= to);
    }}
    // Income by Day: date filter only; the Total row adds up the days shown.
    function filterDaily() {{
      const tbody = document.getElementById('dailyTable').tBodies[0];
      const rows = Array.from(tbody.querySelectorAll('tr:not(.totals-row):not(.no-match)')).filter(r => r.cells.length > 2);
      let shown = 0, trades = 0, cost = 0, sold = 0, pl = 0;
      const val = (r, i) => parseFloat(r.cells[i].getAttribute('data-value')) || 0;
      rows.forEach(row => {{
        const ok = dfInRange('dailyTable', row);
        row.style.display = ok ? '' : 'none';
        if (!ok) return;
        shown++; trades += val(row, 1); cost += val(row, 2); sold += val(row, 3); pl += val(row, 4);
      }});
      setNoMatch('dailyTable', rows.length > 0 && shown === 0, 'No trading days in this date range.');
      const totals = tbody.querySelector('tr.totals-row');
      if (!totals) return;
      totals.style.display = shown ? '' : 'none';
      if (!shown) return;
      const gain = cost ? pl / cost * 100 : 0;
      totals.cells[1].textContent = trades;
      totals.cells[2].textContent = fmtMoneyJS(cost);
      totals.cells[3].textContent = fmtMoneyJS(sold);
      totals.cells[4].textContent = fmtMoneyJS(pl);
      totals.cells[4].className = 'num ' + (pl >= 0 ? 'pos' : 'neg');
      totals.cells[5].textContent = pctJS(gain);
      totals.cells[5].className = 'num ' + (gain >= 0 ? 'pos' : 'neg');
    }}

    // Closed Orders tables (all trades, and the QQQ momentum one): date filter
    // plus symbol/date search; the Total row (incl. Profit / (Loss)) is
    // recomputed for whatever is visible.
    function filterClosed(tableId, searchId) {{
      const table = document.getElementById(tableId);
      if (!table) return;
      const tbody = table.tBodies[0];
      const totals = tbody.querySelector('tr.totals-row');
      const q = parseSearch(searchId);
      const hasQuery = q.symbols.length > 0 || q.dates.length > 0;
      const rows = Array.from(tbody.querySelectorAll('tr:not(.totals-row):not(.no-match)')).filter(r => r.cells.length > 2);
      let shown = 0, cost = 0, proceeds = 0, pl = 0;
      rows.forEach(row => {{
        const ok = rowMatches(row, q) && dfInRange(tableId, row);
        row.style.display = ok ? '' : 'none';
        if (!ok) return;
        shown++;
        const shares = parseFloat(row.cells[3].getAttribute('data-value'));
        cost += shares * parseFloat(row.cells[4].getAttribute('data-value'));
        proceeds += shares * parseFloat(row.cells[5].getAttribute('data-value'));
        pl += parseFloat(row.cells[6].getAttribute('data-value'));
      }});
      setNoMatch(tableId, rows.length > 0 && shown === 0,
        'No closed orders in this date range' + (hasQuery ? ' for ' + describeQuery(q) : '') + '.');
      if (!totals) return;
      if (shown === 0) {{
        totals.style.display = 'none';
      }} else {{
        totals.style.display = '';
        const gain = cost ? pl / cost * 100 : 0;
        totals.cells[4].textContent = fmtMoneyJS(cost);
        totals.cells[5].textContent = fmtMoneyJS(proceeds);
        totals.cells[6].textContent = fmtMoneyJS(pl);
        totals.cells[6].className = 'num ' + (pl >= 0 ? 'pos' : 'neg');
        totals.cells[7].textContent = pctJS(gain);
        totals.cells[7].className = 'num ' + (gain >= 0 ? 'pos' : 'neg');
      }}
    }}

    // P&L card pop-ups: show the card's hidden breakdown (.card-pop) in one
    // floating box under the card on hover / keyboard focus / tap.
    (function() {{
      const pop = document.getElementById('cardPop');
      if (!pop) return;
      let shownFor = null;
      function show(card) {{
        const src = card.querySelector('.card-pop');
        if (!src) return;
        pop.innerHTML = src.innerHTML;
        pop.style.display = 'block';
        const r = card.getBoundingClientRect();
        const w = pop.offsetWidth;
        const left = Math.max(8, Math.min(r.left, window.innerWidth - w - 8));
        pop.style.left = left + 'px';
        pop.style.top = (r.bottom + 6) + 'px';
        shownFor = card;
      }}
      function hide() {{ pop.style.display = 'none'; shownFor = null; }}
      document.querySelectorAll('.card.has-pop').forEach(card => {{
        card.addEventListener('mouseenter', () => show(card));
        card.addEventListener('mouseleave', hide);
        card.addEventListener('focus', () => show(card));
        card.addEventListener('blur', hide);
        card.addEventListener('click', e => {{ e.stopPropagation(); shownFor === card ? hide() : show(card); }});
      }});
      document.addEventListener('click', hide);
      window.addEventListener('scroll', hide, {{ passive: true }});
    }})();

    // Daily Profit / (Loss): a checked box shows only that strategy; none (default) or both checked shows both.
    (function() {{
      const q = document.getElementById('plShowQqq'), o = document.getElementById('plShowOrb');
      if (!q || !o) return;
      const KEY = 'dayDashPlView';
      try {{ const v = JSON.parse(localStorage.getItem(KEY) || '{{}}'); q.checked = !!v.qqq; o.checked = !!v.orb; }} catch (e) {{}}
      function show() {{
        const view = strategyView();
        document.querySelectorAll('.pl-view').forEach(el => {{ el.hidden = el.getAttribute('data-view') !== view; }});
        const net = document.querySelector('.pl-net-key');
        if (net) net.style.display = view === 'both' ? '' : 'none';
        try {{ localStorage.setItem(KEY, JSON.stringify({{qqq: q.checked, orb: o.checked}})); }} catch (e) {{}}
        renderAccountCards();
      }}
      // On load dfRestore() fills the trade cards, once the saved date range is back.
      const pick = () => {{ show(); updateStats(statsTable); }};
      q.addEventListener('change', pick); o.addEventListener('change', pick);
      show();
    }})();

    (function() {{
      const tooltip = document.getElementById('plTooltip');
      // The P&L chart's own wrapper (the QQQ chart above also uses .chart-wrap).
      const chartWrap = tooltip && tooltip.parentElement;
      if (!tooltip || !chartWrap) return;
      chartWrap.querySelectorAll('.pl-bar').forEach(bar => {{
        bar.addEventListener('mousemove', e => {{
          const wrapRect = chartWrap.getBoundingClientRect();
          tooltip.textContent = `${{bar.getAttribute('data-date')}}: ${{bar.getAttribute('data-pl')}}\nQQQ momentum: ${{bar.getAttribute('data-qqq')}}\nDay trading: ${{bar.getAttribute('data-orb')}}`;
          tooltip.style.left = (e.clientX - wrapRect.left) + 'px';
          tooltip.style.top = (e.clientY - wrapRect.top) + 'px';
          tooltip.style.display = 'block';
        }});
        bar.addEventListener('mouseleave', () => {{ tooltip.style.display = 'none'; }});
      }});
    }})();

    // --- Live refresh: pulls fresh account/positions/orders from a small
    // read-only proxy (holds the Alpaca keys server-side) and re-renders the
    // Open Positions / Recent Orders tables + header cards in place. Only
    // active if a proxy URL was configured when this page was generated;
    // Closed Orders / Income by Day / the P&L chart are NOT updated here —
    // those only change once a position actually closes, which requires a
    // real bot session, so they still only refresh via the normal pipeline.
    const REFRESH_ENDPOINT = {REFRESH_ENDPOINT!r};
    // What each order did (open/close, entry price, realized P&L) as of this build.
    const ORDER_OUTCOMES = {order_outcomes_json};
    const REFRESH_TOKEN = {REFRESH_TOKEN!r};

    // --- Settings panel: view/edit config.py's tunable parameters and save
    // them to settings.json in the repo (via a PHP proxy that commits
    // through the GitHub API), not to this browser — so every browser sees
    // the same values. Reading is done straight from the public repo (no
    // proxy needed); INITIAL_SETTINGS is the snapshot as of when this page
    // was last generated, used as an instant fallback if the live re-fetch
    // on open fails.
    const SETTINGS_SAVE_ENDPOINT = {SETTINGS_SAVE_ENDPOINT!r};
    const SETTINGS_SOURCE_URL = {SETTINGS_SOURCE_URL!r};
    const SETTINGS_FIELDS = {settings_fields_json};
    const INITIAL_SETTINGS = {current_settings_json};

    const SETTINGS_API_URL = 'https://api.github.com/repos/patrickobirmingham-eng/POB-CL-DT/contents/settings.json';
    const SAVED_KEY = 'orb-dashboard-last-saved-settings';
    function rememberSavedSettings(values) {{
      try {{ localStorage.setItem(SAVED_KEY, JSON.stringify({{ at: Date.now(), values: values }})); }} catch (e) {{ /* ignore */ }}
    }}
    function recentlySavedSettings() {{
      try {{
        const rec = JSON.parse(localStorage.getItem(SAVED_KEY) || 'null');
        if (rec && Date.now() - rec.at < 10 * 60 * 1000) return rec.values || {{}};
      }} catch (e) {{ /* ignore */ }}
      return {{}};
    }}

    function formatFieldValue(field, raw) {{
      if (field.type === 'percent') return raw == null ? '' : (Number(raw) * 100);
      if (field.type === 'watchlist') return Array.isArray(raw) ? raw.join(', ') : (raw || '');
      if (field.type === 'nullable_number') return raw == null ? '' : raw;
      return raw;
    }}

    function parseFieldValue(field, el) {{
      if (field.type === 'bool') return el.checked;
      if (field.type === 'watchlist') {{
        return el.value.split(',').map(s => s.trim().toUpperCase()).filter(Boolean);
      }}
      if (field.type === 'text' || field.type === 'time' || field.type === 'select') return el.value;
      if (field.type === 'nullable_number') {{
        const t = el.value.trim();
        return t === '' ? null : Number(t);
      }}
      if (field.type === 'percent') {{
        const t = el.value.trim();
        return t === '' ? null : Number(t) / 100;
      }}
      return Number(el.value);
    }}

    function renderSettingsForm(values) {{
      const order = [];
      const byGroup = {{}};
      SETTINGS_FIELDS.forEach(f => {{
        if (!byGroup[f.group]) {{ byGroup[f.group] = []; order.push(f.group); }}
        byGroup[f.group].push(f);
      }});
      let html = '';
      order.forEach(g => {{
        html += '<div class="settings-group"><h3>' + g + '</h3>';
        byGroup[g].forEach(f => {{
          const val = formatFieldValue(f, values[f.key]);
          const hint = f.hint ? ('<span class="settings-hint">' + f.hint + '</span>') : '';
          const tipText = f.tooltip ? String(f.tooltip).replace(/"/g, '&quot;') : '';
          const info = tipText ? ('<span class="settings-info" title="' + tipText + '">ⓘ</span>') : '';
          const id = 'set_' + f.key;
          let control;
          if (f.type === 'bool') {{
            control = '<input type="checkbox" id="' + id + '" ' + (val ? 'checked' : '') + '>';
          }} else if (f.type === 'select') {{
            const opts = (f.options || []).map(o =>
              '<option value="' + o + '" ' + (o === val ? 'selected' : '') + '>' + o + '</option>'
            ).join('');
            control = '<select id="' + id + '">' + opts + '</select>';
          }} else if (f.type === 'time') {{
            control = '<input type="time" id="' + id + '" value="' + (val || '') + '">';
          }} else if (f.type === 'watchlist') {{
            control = '<textarea id="' + id + '">' + (val || '') + '</textarea>';
          }} else if (f.type === 'text') {{
            const safe = (val ?? '').toString().replace(/"/g, '&quot;');
            control = '<input type="text" id="' + id + '" value="' + safe + '">';
          }} else {{
            const step = f.step != null ? f.step : 'any';
            const min = f.min != null ? (' min="' + f.min + '"') : '';
            control = '<input type="number" step="' + step + '"' + min + ' id="' + id + '" value="' + (val ?? '') + '">';
          }}
          const prefix = f.prefix ? ('<span class="suffix">' + f.prefix + '</span>') : '';
          const suffix = f.suffix ? ('<span class="suffix">' + f.suffix + '</span>') : '';
          if (f.type === 'watchlist') {{
            html += '<div class="settings-row" style="flex-direction:column; align-items:stretch;">'
              + '<label for="' + id + '">' + f.label + info + hint + '</label>' + control + '</div>';
          }} else {{
            html += '<div class="settings-row">'
              + '<label for="' + id + '">' + f.label + info + hint + '</label>'
              + '<div class="settings-control">' + prefix + control + suffix + '</div></div>';
          }}
        }});
        html += '</div>';
      }});
      document.getElementById('settingsBody').innerHTML = html;
    }}

    function collectSettingsValues() {{
      const out = {{}};
      SETTINGS_FIELDS.forEach(f => {{
        const el = document.getElementById('set_' + f.key);
        if (!el) return;
        out[f.key] = parseFieldValue(f, el);
      }});
      return out;
    }}

    // settings.json as committed on main: {{ values, fromApi }}. values is null
    // if neither source answered.
    async function fetchRepoSettings() {{
      for (const [url, headers, fromApi] of [
        [SETTINGS_API_URL + '?ref=main&_=' + Date.now(), {{ 'Accept': 'application/vnd.github.raw+json' }}, true],
        [SETTINGS_SOURCE_URL + '?_=' + Date.now(), {{}}, false],
      ]) {{
        try {{
          const resp = await fetch(url, {{ headers: headers, cache: 'no-store' }});
          if (resp.ok) return {{ values: await resp.json(), fromApi: fromApi }};
        }} catch (e) {{ /* try next source */ }}
      }}
      return {{ values: null, fromApi: false }};
    }}

    async function openSettingsModal() {{
      document.getElementById('settingsModal').style.display = 'flex';
      const statusEl = document.getElementById('settingsStatus');
      statusEl.textContent = '';
      statusEl.className = 'settings-status';
      document.getElementById('settingsBody').innerHTML = '<div class="settings-loading">Loading current settings…</div>';
      let values = INITIAL_SETTINGS;
      // raw.githubusercontent.com is CDN-cached for a few minutes, so right
      // after a save it can still return the OLD file. The GitHub contents
      // API is much fresher; try it first, then the raw URL as a fallback.
      const repo = await fetchRepoSettings();
      if (repo.values) values = Object.assign({{}}, INITIAL_SETTINGS, repo.values);
      // If this browser saved within the last 10 minutes, those values win
      // only over a possibly stale copy (the CDN fallback or the page
      // snapshot). The contents API is authoritative: overriding it is how a
      // save that never reached the repo once showed as applied.
      if (!repo.fromApi) values = Object.assign({{}}, values, recentlySavedSettings());
      renderSettingsForm(values);
    }}

    function closeSettingsModal() {{
      document.getElementById('settingsModal').style.display = 'none';
    }}

    async function saveSettings() {{
      const statusEl = document.getElementById('settingsStatus');
      const btn = document.getElementById('settingsSaveBtn');
      const tokenEl = document.getElementById('settingsToken');
      const token = tokenEl.value;
      if (!token) {{
        statusEl.textContent = 'Enter the passcode to save.';
        statusEl.className = 'settings-status err';
        return;
      }}
      const values = collectSettingsValues();
      btn.disabled = true;
      statusEl.textContent = 'Saving…';
      statusEl.className = 'settings-status info';
      try {{
        const resp = await fetch(SETTINGS_SAVE_ENDPOINT, {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ token: token, settings: values }}),
        }});
        const data = await resp.json().catch(() => ({{}}));
        if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
        tokenEl.value = '';
        // The proxy can answer ok without changing the file (it once
        // committed an empty change), so check what main actually holds.
        statusEl.textContent = 'Saved; checking the repo…';
        await new Promise(r => setTimeout(r, 2000));
        const repo = await fetchRepoSettings();
        if (repo.fromApi) {{
          const same = (a, b) => (typeof a === 'number' && typeof b === 'number')
            ? Math.abs(a - b) <= 1e-9 * Math.max(1, Math.abs(a)) : JSON.stringify(a) === JSON.stringify(b);
          const missed = SETTINGS_FIELDS.map(f => f.key).filter(k => k in values && !same(repo.values[k], values[k]));
          if (missed.length) {{
            renderSettingsForm(Object.assign({{}}, INITIAL_SETTINGS, repo.values));
            throw new Error('the proxy reported success, but settings.json on main still has the old '
              + 'value for ' + missed.join(', ') + '. The form now shows what the bot will use.');
          }}
          statusEl.textContent = 'Saved and confirmed in the repo. The bot picks this up when its next session starts.';
        }} else {{
          rememberSavedSettings(values);
          statusEl.textContent = 'Saved, but the repo could not be checked. The bot picks this up when its next session starts.';
        }}
        statusEl.className = 'settings-status ok';
      }} catch (e) {{
        statusEl.textContent = 'Save failed: ' + e.message;
        statusEl.className = 'settings-status err';
      }} finally {{
        btn.disabled = false;
      }}
    }}

    function fmtMoneyJS(v) {{
      if (v === null || v === undefined || isNaN(v)) return '—';
      const n = Number(v);
      const sign = n < 0 ? '-' : '';
      return sign + '$' + Math.abs(n).toLocaleString('en-US', {{minimumFractionDigits: 2, maximumFractionDigits: 2}});
    }}
    function pctJS(v) {{
      if (v === null || v === undefined || isNaN(v)) return '—';
      return (v >= 0 ? '+' : '') + Number(v).toFixed(2) + '%';
    }}
    function cls(v) {{ return (v === null || v === undefined || isNaN(v)) ? '' : (v >= 0 ? 'pos' : 'neg'); }}

    function snapshotPrices(snapshots, symbol) {{
      const snap = snapshots ? snapshots[symbol] : null;
      if (!snap) return [null, null];
      let current = null;
      if (snap.latestTrade && snap.latestTrade.p != null) current = Number(snap.latestTrade.p);
      else if (snap.dailyBar && snap.dailyBar.c != null) current = Number(snap.dailyBar.c);
      let lastday = null;
      if (snap.prevDailyBar && snap.prevDailyBar.c != null) lastday = Number(snap.prevDailyBar.c);
      return [current, lastday];
    }}

    function buildPositionsRows(positions, names) {{
      if (!positions || positions.length === 0) {{
        return "<tr><td colspan='12' class='muted'>No open positions</td></tr>";
      }}
      let rows = '';
      let totalCost = 0, totalMkt = 0, totalPl = 0, totalToday = 0;
      positions.forEach(p => {{
        const qty = Number(p.qty);
        const current = Number(p.current_price);
        const avgEntry = Number(p.avg_entry_price);
        const costBasis = Number(p.cost_basis);
        const mktValue = Number(p.market_value);
        const pl = Number(p.unrealized_pl);
        const gainPct = Number(p.unrealized_plpc) * 100;
        const lastday = p.lastday_price != null ? Number(p.lastday_price) : current;
        const dailyChange = current - lastday;
        const dailyPct = p.change_today != null ? Number(p.change_today) * 100
          : (lastday ? (dailyChange / lastday * 100) : 0);
        const todaysChange = qty * dailyChange;
        totalCost += costBasis; totalMkt += mktValue; totalPl += pl; totalToday += todaysChange;
        const name = (names && names[p.symbol]) || p.symbol;
        rows += `<tr>
          <td data-value="${{p.symbol}}">${{p.symbol}}</td>
          <td data-value="${{name}}">${{name}}</td>
          <td class="num" data-value="${{qty}}">${{p.qty}}</td>
          <td class="num" data-value="${{current}}">${{fmtMoneyJS(current)}}</td>
          <td class="num" data-value="${{avgEntry}}">${{fmtMoneyJS(avgEntry)}}</td>
          <td class="num" data-value="${{costBasis}}">${{fmtMoneyJS(costBasis)}}</td>
          <td class="num" data-value="${{mktValue}}">${{fmtMoneyJS(mktValue)}}</td>
          <td class="num ${{cls(pl)}}" data-value="${{pl}}">${{fmtMoneyJS(pl)}}</td>
          <td class="num ${{cls(gainPct)}}" data-value="${{gainPct}}">${{pctJS(gainPct)}}</td>
          <td class="num ${{cls(dailyChange)}}" data-value="${{dailyChange}}">${{fmtMoneyJS(dailyChange)}}</td>
          <td class="num ${{cls(dailyPct)}}" data-value="${{dailyPct}}">${{pctJS(dailyPct)}}</td>
          <td class="num ${{cls(todaysChange)}}" data-value="${{todaysChange}}">${{fmtMoneyJS(todaysChange)}}</td>
        </tr>`;
      }});
      rows += `<tr class="totals-row">
        <td>Total</td><td></td><td></td><td></td><td></td>
        <td class="num">${{fmtMoneyJS(totalCost)}}</td>
        <td class="num">${{fmtMoneyJS(totalMkt)}}</td>
        <td class="num ${{cls(totalPl)}}">${{fmtMoneyJS(totalPl)}}</td>
        <td></td><td></td><td></td>
        <td class="num ${{cls(totalToday)}}">${{fmtMoneyJS(totalToday)}}</td>
      </tr>`;
      return rows;
    }}

    const TERMINAL_ORDER_STATUSES = new Set(['filled', 'canceled', 'expired', 'rejected', 'done_for_day', 'replaced']);

    function buildOpenOrdersRows(orders, names, positions, snapshots) {{
      const openOrders = (orders || []).filter(o => !TERMINAL_ORDER_STATUSES.has(o.status));
      if (openOrders.length === 0) {{
        return "<tr><td colspan='17' class='muted'>No open orders</td></tr>";
      }}
      const positionsBySymbol = {{}};
      (positions || []).forEach(p => {{ positionsBySymbol[p.symbol] = p; }});
      let rows = '';
      let totalPl = 0, totalCostBasis = 0, totalStopPl = 0, totalStopCostBasis = 0, totalCurrentMktValue = 0;
      openOrders.forEach(o => {{
        const submittedDt = new Date(o.submitted_at);
        const submitted = submittedDt.toLocaleString('en-US', {{
          timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit',
          hour: '2-digit', minute: '2-digit',
        }});
        const side = o.side || '—';
        const status = o.status || '—';
        const qty = o.qty != null ? Number(o.qty) : 0;
        const limitPrice = o.limit_price != null ? Number(o.limit_price) : null;
        const stopPrice = o.stop_price != null ? Number(o.stop_price) : null;
        const [currentPrice] = snapshotPrices(snapshots, o.symbol);
        const pos = positionsBySymbol[o.symbol];
        const purchasePrice = pos ? Number(pos.avg_entry_price) : null;
        const deltaPrice = (purchasePrice != null && currentPrice != null) ? (currentPrice - purchasePrice) : null;
        const currentMktValue = deltaPrice != null ? (qty * deltaPrice) : null;
        if (currentMktValue != null) {{ totalCurrentMktValue += currentMktValue; }}
        const limitMinusPurchase = (limitPrice != null && purchasePrice != null) ? (limitPrice - purchasePrice) : null;

        let projectedPl = null, projectedPct = null;
        if (limitPrice != null && purchasePrice != null) {{
          const perShare = side === 'sell' ? (limitPrice - purchasePrice) : (purchasePrice - limitPrice);
          projectedPl = qty * perShare;
          projectedPct = purchasePrice ? (perShare / purchasePrice * 100) : null;
          totalPl += projectedPl;
          totalCostBasis += qty * purchasePrice;
        }}

        let projectedStopPl = null, projectedStopPct = null;
        if (stopPrice != null && purchasePrice != null) {{
          const stopPerShare = side === 'sell' ? (stopPrice - purchasePrice) : (purchasePrice - stopPrice);
          projectedStopPl = qty * stopPerShare;
          projectedStopPct = purchasePrice ? (stopPerShare / purchasePrice * 100) : null;
          totalStopPl += projectedStopPl;
          totalStopCostBasis += qty * purchasePrice;
        }}

        const name = (names && names[o.symbol]) || o.symbol;
        rows += `<tr>
          <td data-value="${{submittedDt.toISOString()}}">${{submitted}}</td>
          <td data-value="${{o.symbol}}">${{o.symbol}}</td>
          <td data-value="${{name}}">${{name}}</td>
          <td class="${{side === 'buy' ? 'pos' : 'neg'}}" data-value="${{side}}">${{side.toUpperCase()}}</td>
          <td class="num" data-value="${{qty}}">${{o.qty}}</td>
          <td data-value="${{status}}">${{status}}</td>
          <td class="num" data-value="${{currentPrice ?? ''}}">${{currentPrice != null ? fmtMoneyJS(currentPrice) : '—'}}</td>
          <td class="num" data-value="${{currentMktValue ?? ''}}">${{currentMktValue != null ? fmtMoneyJS(currentMktValue) : '—'}}</td>
          <td class="num" data-value="${{purchasePrice ?? ''}}">${{purchasePrice != null ? fmtMoneyJS(purchasePrice) : '—'}}</td>
          <td class="num ${{cls(deltaPrice)}}" data-value="${{deltaPrice ?? ''}}">${{deltaPrice != null ? fmtMoneyJS(deltaPrice) : '—'}}</td>
          <td class="num" data-value="${{limitPrice ?? ''}}">${{limitPrice != null ? fmtMoneyJS(limitPrice) : '—'}}</td>
          <td class="num ${{cls(limitMinusPurchase)}}" data-value="${{limitMinusPurchase ?? ''}}">${{limitMinusPurchase != null ? fmtMoneyJS(limitMinusPurchase) : '—'}}</td>
          <td class="num ${{cls(projectedPl)}}" data-value="${{projectedPl ?? ''}}">${{projectedPl != null ? fmtMoneyJS(projectedPl) : '—'}}</td>
          <td class="num ${{cls(projectedPct)}}" data-value="${{projectedPct ?? ''}}">${{projectedPct != null ? pctJS(projectedPct) : '—'}}</td>
          <td class="num" data-value="${{stopPrice ?? ''}}">${{stopPrice != null ? fmtMoneyJS(stopPrice) : '—'}}</td>
          <td class="num ${{cls(projectedStopPl)}}" data-value="${{projectedStopPl ?? ''}}">${{projectedStopPl != null ? fmtMoneyJS(projectedStopPl) : '—'}}</td>
          <td class="num ${{cls(projectedStopPct)}}" data-value="${{projectedStopPct ?? ''}}">${{projectedStopPct != null ? pctJS(projectedStopPct) : '—'}}</td>
        </tr>`;
      }});

      const totalPct = totalCostBasis ? (totalPl / totalCostBasis * 100) : null;
      const totalStopPct = totalStopCostBasis ? (totalStopPl / totalStopCostBasis * 100) : null;
      rows += `<tr class="totals-row">
        <td>Total</td><td></td><td></td><td></td><td></td><td></td><td></td>
        <td class="num ${{cls(totalCurrentMktValue)}}">${{fmtMoneyJS(totalCurrentMktValue)}}</td>
        <td></td><td></td><td></td><td></td>
        <td class="num ${{cls(totalPl)}}">${{fmtMoneyJS(totalPl)}}</td>
        <td class="num ${{cls(totalPct)}}">${{totalPct != null ? pctJS(totalPct) : '—'}}</td>
        <td></td>
        <td class="num ${{cls(totalStopPl)}}">${{fmtMoneyJS(totalStopPl)}}</td>
        <td class="num ${{cls(totalStopPct)}}">${{totalStopPct != null ? pctJS(totalStopPct) : '—'}}</td>
      </tr>`;
      return rows;
    }}

    // Same matching as order_outcomes() in dashboard.py: orders known at build
    // time use the stored result; newer fills continue from the open lots.
    function liveOutcomes(orders) {{
      const info = JSON.parse(JSON.stringify(ORDER_OUTCOMES.known));  // fresh copy every refresh
      const lots = {{}};
      Object.entries(ORDER_OUTCOMES.lots || {{}}).forEach(([s, q]) => lots[s] = q.map(l => l.slice()));
      const byId = {{}};
      (orders || []).forEach(o => byId[o.id] = o);
      const fresh = (orders || []).filter(o => !info[o.id] && Number(o.filled_qty || 0) > 0 && o.filled_avg_price != null && (o.side === 'buy' || o.side === 'sell'))
        .sort((a, b) => new Date(a.filled_at || a.submitted_at) - new Date(b.filled_at || b.submitted_at));
      fresh.forEach(o => {{
        // A replacement order's fill includes what the order it replaced
        // already filled (see _fills() in dashboard.py): count only the rest.
        let fq = Number(o.filled_qty || 0), price = Number(o.filled_avg_price);
        const prev = o.replaces ? byId[o.replaces] : null;
        const pq = prev && prev.filled_avg_price != null ? Number(prev.filled_qty || 0) : 0;
        if (pq > 0 && fq >= pq) {{
          const cost = fq * price - pq * Number(prev.filled_avg_price);
          fq -= pq;
          if (fq <= 1e-9) {{ info[o.id] = {{ open_qty: 0 }}; return; }}
          price = cost / fq;
        }}
        const sign = o.side === 'buy' ? 1 : -1;
        const q = lots[o.symbol] = lots[o.symbol] || [];
        let remaining = fq, closedQty = 0, entryCost = 0, pl = 0, kindClosed = null;
        while (remaining > 1e-9 && q.length && (q[0][0] > 0) !== (sign > 0)) {{
          const lot = q[0], m = Math.min(remaining, Math.abs(lot[0]));
          kindClosed = lot[0] > 0 ? 'long' : 'short';
          pl += m * (lot[0] > 0 ? price - lot[1] : lot[1] - price);
          entryCost += m * lot[1]; closedQty += m;
          if (info[lot[2]]) info[lot[2]].open_qty -= m;
          lot[0] -= m * (lot[0] > 0 ? 1 : -1); remaining -= m;
          if (Math.abs(lot[0]) <= 1e-9) q.shift();
        }}
        const rec = {{ open_qty: 0 }};
        if (closedQty > 0) Object.assign(rec, {{ kind: 'close_' + kindClosed, entry: entryCost / closedQty, pl, gain: entryCost ? pl / entryCost * 100 : null }});
        if (remaining > 1e-9) {{ q.push([sign * remaining, price, o.id]); rec.open_qty = remaining; if (!closedQty) rec.kind = sign > 0 ? 'open_long' : 'open_short'; }}
        info[o.id] = rec;
      }});
      return info;
    }}
    const ACTION_LABELS = {{ open_long: 'Buy &middot; open long', close_long: 'Sell &middot; close long',
                             open_short: 'Sell short &middot; open', close_short: 'Buy to cover &middot; close short' }};

    function buildOrdersRows(orders, names, snapshots) {{
      if (!orders || orders.length === 0) {{
        return "<tr><td colspan='11' class='muted'>No orders yet</td></tr>";
      }}
      const outcomes = liveOutcomes(orders);
      let rows = '';
      orders.forEach(o => {{
        const submittedDt = new Date(o.submitted_at);
        const submitted = submittedDt.toLocaleString('en-US', {{
          timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit',
          hour: '2-digit', minute: '2-digit',
        }});
        const side = o.side || '—';
        const status = o.status || '—';
        const filledPrice = o.filled_avg_price != null ? Number(o.filled_avg_price) : null;
        const qty = o.qty != null ? Number(o.qty) : 0;
        const [current] = snapshotPrices(snapshots, o.symbol);
        const oc = outcomes[o.id];
        const kind = oc ? oc.kind : null;
        const action = ACTION_LABELS[kind] || side.toUpperCase();
        let entry = null, pl = null, gain = null, note = '';
        if (kind && kind.startsWith('close')) {{ entry = oc.entry; pl = oc.pl; gain = oc.gain; }}
        else if (kind && oc.open_qty > 1e-9 && current != null && filledPrice) {{
          const sg = kind === 'open_long' ? 1 : -1;
          pl = sg * oc.open_qty * (current - filledPrice); gain = sg * (current - filledPrice) / filledPrice * 100;
          note = ' <span class="muted pl-note">open</span>';
        }} else if (kind && oc.open_qty > 1e-9) note = '<span class="muted pl-note">still open</span>';
        else if (kind) note = '<span class="muted pl-note">closed &ndash; see close row</span>';
        const plHtml = pl != null ? fmtMoneyJS(pl) + note : (note || '—');
        const name = (names && names[o.symbol]) || o.symbol;
        rows += `<tr data-status="${{status}}">
          <td data-value="${{submittedDt.toISOString()}}">${{submitted}}</td>
          <td data-value="${{o.symbol}}">${{o.symbol}}</td>
          <td data-value="${{name}}">${{name}}</td>
          <td class="${{kind && kind.startsWith('close') ? 'act-close' : 'act-open'}}" data-value="${{kind || side}}">${{action}}</td>
          <td class="num" data-value="${{qty}}">${{o.qty}}</td>
          <td data-value="${{status}}">${{status}}</td>
          <td class="num" data-value="${{filledPrice ?? ''}}">${{filledPrice != null ? fmtMoneyJS(filledPrice) : '—'}}</td>
          <td class="num" data-value="${{entry ?? ''}}">${{entry != null ? fmtMoneyJS(entry) : '—'}}</td>
          <td class="num ${{cls(pl)}}" data-value="${{pl ?? ''}}">${{plHtml}}</td>
          <td class="num ${{cls(gain)}}" data-value="${{gain ?? ''}}">${{gain != null ? pctJS(gain) : '—'}}</td>
          <td class="num" data-value="${{current ?? ''}}">${{current != null ? fmtMoneyJS(current) : '—'}}</td>
        </tr>`;
      }});
      return rows;
    }}

    // --- Newer-version check -----------------------------------------------------
    // The bot republishes this page after every trade, but browsers (and GitHub
    // Pages' 10-minute cache) can keep showing the old copy even after a
    // reload. Ask for the published page with a cache-busting URL, and if it
    // was built after this one, switch to it. Runs every minute, when the tab
    // comes back into view, and first thing when Refresh is pressed.
    const PAGE_BUILT = {generated_epoch};
    async function checkForNewerPage(force) {{
      try {{
        const resp = await fetch(location.pathname + '?v=' + Date.now(), {{ cache: 'no-store' }});
        if (!resp.ok) return false;
        const m = (await resp.text()).match(/name="generated-at" content="(\\d+)"/);
        if (!m || Number(m[1]) <= PAGE_BUILT) return false;
        // Don't yank the page away mid-typing; the next check will catch it.
        const el = document.activeElement;
        const typing = el && ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName);
        const modalOpen = document.getElementById('settingsModal').style.display !== 'none';
        if (!force && (typing || modalOpen)) return false;
        location.replace(location.pathname + '?v=' + m[1] + location.hash);
        return true;
      }} catch (e) {{
        return false;
      }}
    }}
    setInterval(() => checkForNewerPage(false), 60000);
    document.addEventListener('visibilitychange', () => {{
      if (document.visibilityState === 'visible') checkForNewerPage(false);
    }});
    checkForNewerPage(false);

    // Status text can be cut off in the header (phones); show it in full on hover.
    (function () {{
      const st = document.getElementById('refreshStatus');
      if (!st) return;
      let timer = null;
      new MutationObserver(() => {{
        clearTimeout(timer);
        // Messages fade after a few seconds ("Refreshing…" stays until done).
        if (st.textContent && st.textContent !== 'Refreshing…') timer = setTimeout(() => {{ st.textContent = ''; }}, 8000);
      }}).observe(st, {{ childList: true, characterData: true, subtree: true }});
    }})();

    async function refreshDashboard() {{
      const btn = document.getElementById('refreshBtn');
      const statusEl = document.getElementById('refreshStatus');
      btn.disabled = true;
      statusEl.textContent = 'Refreshing…';
      if (await checkForNewerPage(true)) return;
      if (!REFRESH_ENDPOINT) {{
        statusEl.textContent = 'Up to date';
        btn.disabled = false;
        return;
      }}
      try {{
        const url = REFRESH_ENDPOINT + '?token=' + encodeURIComponent(REFRESH_TOKEN) + '&_=' + Date.now();
        const resp = await fetch(url);
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));

        ACCOUNT = {{
          equity: Number(data.account.equity), cash: Number(data.account.cash),
          buying_power: Number(data.account.buying_power), multiplier: ACCOUNT.multiplier,
          positions: (data.positions || []).map(p => ({{
            symbol: p.symbol, cost_basis: Number(p.cost_basis) || 0, market_value: Number(p.market_value) || 0,
          }})),
        }};
        renderAccountCards();

        document.querySelector('#openOrdersTable tbody').innerHTML = buildOpenOrdersRows(data.orders, data.names, data.positions, data.snapshots);
        document.querySelector('#positionsTable tbody').innerHTML = buildPositionsRows(data.positions, data.names);
        document.querySelector('#ordersTable tbody').innerHTML = buildOrdersRows(data.orders, data.names, data.snapshots);
        filterOrders();

        const nowD = new Date();
        const now = nowD.toLocaleString('en-US', {{
          timeZone: 'America/New_York', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
        }});
        const day = nowD.toLocaleDateString('en-US', {{ timeZone: 'America/New_York', month: 'short', day: 'numeric' }});
        const time = nowD.toLocaleTimeString('en-US', {{ timeZone: 'America/New_York', hour: 'numeric', minute: '2-digit' }});
        document.getElementById('lastUpdated').innerHTML = '<span class="upd-date">' + day + ', </span>' +
          '<span class="upd-time">' + time + ' ET</span><span class="upd-live"> (live)</span>';
        document.getElementById('updatedInfo').title =
          'Live refresh at ' + now + ' ET. Closed Orders and Income by Day still reflect the last published update.';
        statusEl.textContent = '';

        // Redraw the Concretum Bands chart from today's live minute prices
        // (served by orb-bars.php next to the refresh endpoint).
        if (window.momLiveRefresh) {{
          try {{
            const r = await window.momLiveRefresh(REFRESH_ENDPOINT, REFRESH_TOKEN, data);
            if (r !== 'ok') statusEl.textContent = 'Chart: ' + r;
          }} catch (e) {{
            statusEl.textContent = 'Chart not updated (' + e.message + ')';
          }}
        }}
      }} catch (e) {{
        statusEl.textContent = 'Refresh failed: ' + e.message;
      }} finally {{
        btn.disabled = false;
      }}
    }}

    // Apply the default status filter (Filled only, checked above) on first
    // load, same as if the user had just toggled the checkboxes themselves.
    filterOrders();
    // Date filters: restore the ones chosen last time (default Current Month); this also applies the search boxes.
    dfRestore();

    // --- Dark / light theme toggle ------------------------------------------------
    // Defaults to dark (matches the original look) and remembers the choice
    // per-browser via localStorage. Wrapped in try/catch since localStorage
    // can throw in some browser contexts (private mode, blocked storage).
    function getStoredTheme() {{
      try {{ return localStorage.getItem('orb-dashboard-theme'); }} catch (e) {{ return null; }}
    }}
    function storeTheme(theme) {{
      try {{ localStorage.setItem('orb-dashboard-theme', theme); }} catch (e) {{ /* ignore */ }}
    }}
    function applyTheme(theme) {{
      document.documentElement.setAttribute('data-theme', theme);
      const btn = document.getElementById('themeToggleBtn');
      if (btn) btn.textContent = theme === 'light' ? '☽ Dark' : '☀ Light';
    }}
    function toggleTheme() {{
      const current = document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
      const next = current === 'light' ? 'dark' : 'light';
      applyTheme(next);
      storeTheme(next);
    }}
    applyTheme(getStoredTheme() === 'light' ? 'light' : 'dark');
  </script>
</body>
</html>"""

    with open(OUTPUT_FILE, "w") as f:
        f.write(html)

    print(f"Dashboard written to {OUTPUT_FILE}")


def main():
    generate()


if __name__ == "__main__":
    main()
