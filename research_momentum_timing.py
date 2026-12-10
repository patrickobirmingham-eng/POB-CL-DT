"""
Research: QQQ intraday momentum — better timing for opening and closing trades?

Starts from the live rules (momentum_strategy.py: checks every 30 min 10:00-15:30
ET, long above the noise band / short below it, exit when price crosses back
through max(band, VWAP) / min(band, VWAP), flat by the close) and changes ONE
timing rule at a time. Variants were fixed before any results were seen.

Data: QQQ 1-minute SIP bars (split/dividend adjusted) from 2016, fetched once
and cached in momentum_data/QQQ.pkl. Fixed $100k equity, published sizing
(2% target daily vol, 4x cap; Sharpe does not depend on size), $0.01/share
slippage + $0.0035/share commission per fill; "2x costs" doubles slippage.

A variant counts as better only if, against the current rules, it has:
  BETTER:      overall Sharpe +0.10, after-publication (Jun 2024 on) Sharpe +0.20,
               after-publication Sharpe with 2x costs >= current, profitable years >= current
  LOWER RISK:  overall, after-publication and 2x-cost Sharpe all >= current,
               profitable years >= current, max drawdown <= 75% of current's

Usage: python research_momentum_timing.py [--start 2016-01-01]
Read-only: fetches market data, never places orders.
"""
import argparse
import os
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

import momentum_strategy as ms

EQUITY = 100_000.0
TARGET_VOL = 0.02
MAX_LEV = 4.0
COMMISSION = 0.0035
PUBLISHED = "2024-06-01"
DATA = "momentum_data/QQQ.pkl"


def idx(t: str) -> int:
    """Minute-bar index (09:30 = 0) whose close is the price 'at' time t."""
    return (int(t[:2]) * 60 + int(t[3:])) - (9 * 60 + 30) - 1


def times(first: str, last: str, every: int):
    out, t = [], datetime(2000, 1, 1, int(first[:2]), int(first[3:]))
    end = datetime(2000, 1, 1, int(last[:2]), int(last[3:]))
    while t <= end:
        out.append(t.strftime("%H:%M"))
        t += timedelta(minutes=every)
    return out


@dataclass
class V:
    name: str
    entries: list = field(default_factory=lambda: times("10:00", "15:30", 30))
    exits: list = None             # times an open position is checked for its exit (None = the entry times)
    last_entry: str = "15:30"
    flatten: str = "16:00"         # "16:00" = the closing bar's close
    line: str = "max"              # exit line: "max" = max(band, VWAP) (live), "band", "vwap"
    entry_k: float = 1.0           # entry band width multiple (exits always use 1.0)
    confirm_lag: int = 0           # entry also needs price beyond the band this many minutes earlier
    exit_confirm: int = 1          # exit needs this many consecutive checks showing the exit
    delay: int = 0                 # fill at the open of the bar this many minutes after the check bar


BASE = V("Current rules (30-min checks 10:00-15:30, exit at band/VWAP, flat at 16:00)")
VARIANTS = [
    BASE,
    # --- when to open ---
    replace(BASE, name="Hourly checks 10:00-15:00", entries=times("10:00", "15:00", 60)),
    replace(BASE, name="Hourly checks 10:30-15:30", entries=times("10:30", "15:30", 60)),
    replace(BASE, name="First check 10:30 (skip 10:00)", entries=times("10:30", "15:30", 30)),
    replace(BASE, name="Add a 09:45 check", entries=["09:45"] + times("10:00", "15:30", 30)),
    replace(BASE, name="No new entries after 14:30", last_entry="14:30"),
    replace(BASE, name="No new entries after 15:00", last_entry="15:00"),
    replace(BASE, name="Entry confirmed: beyond band now and 15 min earlier", confirm_lag=15),
    replace(BASE, name="Entry band 1.25x wider", entry_k=1.25),
    replace(BASE, name="Entry band 0.75x narrower", entry_k=0.75),
    # --- when to close ---
    replace(BASE, name="Exit checks every 15 min", exits=times("10:00", "15:45", 15)),
    replace(BASE, name="Exit checks every 5 min", exits=times("10:00", "15:55", 5)),
    replace(BASE, name="Exit checks hourly (entries every 30 min)", exits=times("10:00", "15:00", 60)),
    replace(BASE, name="Exit line: band only (ignore VWAP)", line="band"),
    replace(BASE, name="Exit line: VWAP only", line="vwap"),
    replace(BASE, name="Exit needs 2 checks in a row", exit_confirm=2),
    replace(BASE, name="Flat at 15:45 (what live does)", flatten="15:45"),
    replace(BASE, name="Flat at 15:30", flatten="15:30"),
    # --- combination already suggested by earlier research (60-min checks) ---
    replace(BASE, name="Hourly entries, exits every 30 min", entries=times("10:00", "15:00", 60),
            exits=times("10:00", "15:30", 30)),
    # --- realism check, not a candidate ---
    replace(BASE, name="(check) current rules, filled 1 min after the check", delay=1),
]


LIVE = replace(BASE, name="Live today (current rules, flat at 15:45)", flatten="15:45")
ROBUST = [
    LIVE,
    replace(LIVE, name="Exit needs 2 checks in a row, flat 15:45", exit_confirm=2),
    replace(LIVE, name="Exit needs 3 checks in a row, flat 15:45", exit_confirm=3),
    replace(LIVE, name="Exits checked every 15 min, need 2 in a row", exits=times("10:00", "15:30", 15), exit_confirm=2),
    replace(LIVE, name="Exits checked every 15 min, need 3 in a row", exits=times("10:00", "15:30", 15), exit_confirm=3),
    replace(LIVE, name="Exits checked hourly 10:30-15:30 (other phase)", exits=times("10:30", "15:30", 60)),
    replace(LIVE, name="Exits checked hourly 10:00-15:00", exits=times("10:00", "15:00", 60)),
    replace(LIVE, name="Exit needs 2 in a row, filled 1 min late", exit_confirm=2, delay=1),
]


def fetch(start):
    from dotenv import load_dotenv
    load_dotenv()
    from alpaca.data.historical import StockHistoricalDataClient
    from research_spy_momentum import fetch_minutes, ET
    key, secret = os.getenv("APCA_API_KEY_ID"), os.getenv("APCA_API_SECRET_KEY")
    if not key or not secret:
        raise SystemExit("Set APCA_API_KEY_ID / APCA_API_SECRET_KEY.")
    client = StockHistoricalDataClient(key, secret)
    s = datetime.fromisoformat(start).replace(tzinfo=ET)
    m = fetch_minutes(client, "QQQ", s, datetime.now(ET) - timedelta(minutes=20))
    os.makedirs(os.path.dirname(DATA), exist_ok=True)
    m.to_pickle(DATA)
    return m


def prepare(m: pd.DataFrame):
    """Per-day numpy arrays on the 390-minute grid + sigma profile and daily vol."""
    raw = []
    for d, g in m.groupby(m.index.date):
        if len(g) < 300:
            continue
        b, o = ms.prepare_day(g)
        raw.append({"date": str(d), "open": o, "bars": b, "close": float(b["close"].iloc[-1])})
    days = []
    for i in range(ms.LOOKBACK + 1, len(raw)):
        sigma = ms.sigma_profile([h["bars"] for h in raw[i - ms.LOOKBACK:i]]).to_numpy()
        vol = ms.daily_vol([h["close"] for h in raw[i - ms.LOOKBACK - 1:i]])
        if not np.isfinite(vol) or vol <= 0:
            continue
        b = raw[i]["bars"]
        days.append({"date": raw[i]["date"], "open": raw[i]["open"], "pc": raw[i - 1]["close"],
                     "close": b["close"].to_numpy(), "bopen": b["open"].to_numpy(),
                     "vwap": b["vwap"].to_numpy(), "sigma": sigma,
                     "shares": ms.position_size(EQUITY, raw[i]["open"], vol, TARGET_VOL, MAX_LEV),
                     "ret": raw[i]["close"] / raw[i - 1]["close"] - 1})
    return days


def simulate(days, v: V, slip=0.01):
    entry_set = {idx(t) for t in v.entries if t <= v.last_entry}
    exit_set = {idx(t) for t in (v.exits if v.exits is not None else v.entries)}
    checks = sorted({idx(t) for t in v.entries} | exit_set)
    flat_i = 389 if v.flatten == "16:00" else idx(v.flatten)
    checks = [c for c in checks if c < flat_i]
    rows, n_trades = [], 0
    for d in days:
        c, vw, sg, sh = d["close"], d["vwap"], d["sigma"], d["shares"]
        hi_ref, lo_ref = max(d["open"], d["pc"]), min(d["open"], d["pc"])
        pos, entry, pnl, bad = 0, 0.0, 0.0, 0

        def px_at(i):
            j = i + v.delay
            return c[i] if v.delay == 0 else d["bopen"][min(j, 389)]

        def close(i):
            nonlocal pos, pnl
            p = px_at(i)
            fill = p - slip if pos > 0 else p + slip
            pnl += (fill - entry) * sh * pos - COMMISSION * sh
            pos = 0

        def open_(side, i):
            nonlocal pos, entry, pnl, n_trades
            p = px_at(i)
            pos, entry = side, (p + slip if side > 0 else p - slip)
            pnl -= COMMISSION * sh
            n_trades += 1

        for i in checks:
            p = c[i]
            up, lo = hi_ref * (1 + sg[i]), lo_ref * (1 - sg[i])
            held = pos
            exit_now = False
            if pos and i in exit_set:
                if v.line == "max":
                    hit = p < max(up, vw[i]) if pos > 0 else p > min(lo, vw[i])
                elif v.line == "band":
                    hit = p < up if pos > 0 else p > lo
                else:
                    hit = p < vw[i] if pos > 0 else p > vw[i]
                bad = bad + 1 if hit else 0
                exit_now = bad >= v.exit_confirm
            new = 0
            if (pos == 0 or exit_now) and i in entry_set:
                eu, el = hi_ref * (1 + v.entry_k * sg[i]), lo_ref * (1 - v.entry_k * sg[i])
                if p > eu:
                    new = 1
                elif p < el:
                    new = -1
                if new and v.confirm_lag:
                    j = i - v.confirm_lag
                    ok = j >= 0 and (c[j] > hi_ref * (1 + v.entry_k * sg[j]) if new > 0
                                     else c[j] < lo_ref * (1 - v.entry_k * sg[j]))
                    new = new if ok else 0
            if exit_now and new == held:
                continue          # same rule as live: don't close and reopen the same side
            if exit_now:
                close(i)
                bad = 0
            if new:
                open_(new, i)
                bad = 0
        if pos:
            p = c[flat_i] if v.delay == 0 or flat_i == 389 else d["bopen"][min(flat_i + v.delay, 389)]
            fill = p - slip if pos > 0 else p + slip
            pnl += (fill - entry) * sh * pos - COMMISSION * sh
        rows.append({"date": d["date"], "pnl": pnl, "bh": d["ret"]})
    return n_trades, pd.DataFrame(rows)


def stats(df):
    r = df["pnl"] / EQUITY
    sharpe = r.mean() / r.std() * np.sqrt(252) if r.std() > 0 else 0.0
    curve = EQUITY + df["pnl"].cumsum()
    peak = curve.cummax().clip(lower=EQUITY)
    return {"ret": r.sum(), "sharpe": sharpe, "dd": ((peak - curve) / peak).max()}


def evaluate(days, v):
    n, d = simulate(days, v)
    _, d2 = simulate(days, v, slip=0.02)
    d["year"] = d["date"].str[:4]
    oos = d["date"] >= PUBLISHED
    last12 = d["date"] >= (pd.Timestamp(d["date"].iloc[-1]) - pd.DateOffset(years=1)).strftime("%Y-%m-%d")
    return {"n": n, "all": stats(d), "oos": stats(d[oos]), "oos2": stats(d2[d2["date"] >= PUBLISHED]),
            "y12": stats(d[last12]), "yp": sum(1 for _, g in d.groupby("year") if g["pnl"].sum() > 0),
            "yn": d["year"].nunique()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2016-01-01")
    ap.add_argument("--robust", action="store_true", help="follow-up checks on the slower-exit result")
    args = ap.parse_args()
    m = pd.read_pickle(DATA) if os.path.exists(DATA) else fetch(args.start)
    days = prepare(m)
    print(f"{len(days)} days {days[0]['date']}..{days[-1]['date']}")

    lines = []
    def out(s=""):
        print(s, flush=True)
        lines.append(s)

    out("## Research: QQQ momentum — timing of entries and exits")
    out()
    out(f"QQQ 1-minute SIP bars, {days[0]['date']} to {days[-1]['date']} ({len(days)} days). One timing rule "
        f"changed at a time from the live rules; variants fixed before results. $0.01 slippage + $0.0035 "
        f"commission per share per fill. After publication = on/after {PUBLISHED}.")
    out()
    out("| # | Variant | Trades | All: return | All: Sharpe | All: max DD | After pub.: return | After pub.: Sharpe | "
        "After pub., 2x costs | Last 12 mo Sharpe | Profitable years | Verdict |")
    out("|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    res = []
    for k, v in enumerate(ROBUST if args.robust else VARIANTS):
        r = evaluate(days, v)
        res.append(r)
        b = res[0]
        verdict = ""
        if k and not v.name.startswith("(check)") and not args.robust:
            better = (r["all"]["sharpe"] >= b["all"]["sharpe"] + 0.10 and r["oos"]["sharpe"] >= b["oos"]["sharpe"] + 0.20
                      and r["oos2"]["sharpe"] >= b["oos2"]["sharpe"] and r["yp"] >= b["yp"])
            safer = (r["all"]["sharpe"] >= b["all"]["sharpe"] and r["oos"]["sharpe"] >= b["oos"]["sharpe"]
                     and r["oos2"]["sharpe"] >= b["oos2"]["sharpe"] and r["yp"] >= b["yp"]
                     and r["all"]["dd"] <= 0.75 * b["all"]["dd"])
            verdict = "**BETTER**" if better else ("**LOWER RISK**" if safer else "no")
        out(f"| {k} | {v.name} | {r['n']} | {r['all']['ret']:+.1%} | {r['all']['sharpe']:.2f} | {r['all']['dd']:.1%} | "
            f"{r['oos']['ret']:+.1%} | {r['oos']['sharpe']:.2f} | {r['oos2']['sharpe']:.2f} | {r['y12']['sharpe']:.2f} | "
            f"{r['yp']}/{r['yn']} | {verdict} |")
    if args.robust:
        out()
        out("Per year: P&L as % of equity (Sharpe)")
        out()
        sel = ROBUST[:2]
        per = []
        for v in sel:
            _, d = simulate(days, v)
            d["year"] = d["date"].str[:4]
            per.append({y: stats(g) for y, g in d.groupby("year")})
        out("| Year | " + " | ".join(v.name for v in sel) + " |")
        out("|---|" + "---:|" * len(sel))
        for y in per[0]:
            out(f"| {y} | " + " | ".join(f"{p[y]['ret']:+.1%} ({p[y]['sharpe']:.2f})" for p in per) + " |")
        for v in sel:
            _, d = simulate(days, v)
            out(f"- {v.name}: worst day {d['pnl'].min() / EQUITY:+.2%}, best day {d['pnl'].max() / EQUITY:+.2%}, "
                f"losing days {(d['pnl'] < 0).mean():.0%}")
    out()
    out("BETTER = overall Sharpe +0.10 and after-publication Sharpe +0.20 vs current, no worse with 2x costs, at "
        "least as many profitable years. LOWER RISK = no Sharpe worse anywhere, same years, max drawdown at most "
        "75% of current's. With ~19 variants tested, one marginal pass can be luck; treat a lone pass with caution.")
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
