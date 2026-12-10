"""
ORB research: simulate the live ORB rules and a fixed set of variants on real
1-minute bars (from research_orb_data.py), and judge each one on data it was
not tuned on, on up AND down market days.

Simulation (per symbol, per day):
  - Opening range = high/low of the first OR minutes (09:30 + OR).
  - Signal: a minute closes beyond the range (+/- buffer) on volume >= VOL_MULT x
    the range's average minute volume, before the entry cutoff. First signal only.
  - Entry at the NEXT minute's open, plus slippage (the live bot also acts after
    the bar closes).
  - Exits are checked on every minute from the entry minute on: stop (fills at the
    stop, or the bar's open if it gapped through), target (fills at the target),
    breakeven move, trailing stop, flatten at 15:45. If one bar touches both the
    stop and the target, the stop counts (pessimistic).
  - Portfolio: at most MAX_POS open at once and MAX_TRADES per day, taken in
    signal order (ties: highest relative volume first), like the live bot.
Results are in R (multiples of the entry-to-stop risk) after costs.

Market days are classified by QQQ's open-to-close move: up (> +0.3%), down
(< -0.3%), flat otherwise.

Usage: python research_orb_variants.py [--data orb_data] [--only NAME,...]
"""
import argparse
import glob
import os
from dataclasses import dataclass, replace

import warnings

import numpy as np

warnings.filterwarnings("ignore", category=RuntimeWarning)
import pandas as pd

M = 390                      # minutes 09:30..15:59
FLAT_IDX = 375               # 15:45
LOOKBACK = 14
LIVE_START = "2026-09-23"    # first live paper ORB trade, to compare the simulation with real fills


@dataclass(frozen=True)
class V:
    name: str
    or_min: int = 10
    vol_mult: float = 1.5
    buffer: float = 0.0005
    cutoff: int = 330            # minute index of the last allowed signal (330 = 15:00)
    longs: bool = True
    shorts: bool = False
    market: str = "none"         # "none" | "qqq": longs only while QQQ is above its open and VWAP, shorts only below
    market_move: float = 0.0     # with market="qqq": QQQ must also be this far from its open (e.g. 0.0025 = 0.25%)
    market_exit: bool = False    # exit when QQQ crosses back through its VWAP against the trade
    rel_strength: bool = False   # longs only if the stock is beating QQQ since the open (shorts: lagging)
    min_rvol: float = 0.0        # opening-range volume vs its 14-day average (0 = off)
    stop: str = "or"             # "or": other side of the range | "mid": range midpoint | "atr": x ATR14
    stop_atr: float = 0.1
    target_r: float = 2.0        # 0 = no target (hold to the flatten)
    breakeven_r: float = 1.0     # 0 = off
    trail_r: float = 0.0         # trailing stop distance in R from the best price (0 = off)
    max_pos: int = 6
    max_trades: int = 6
    min_range: float = 0.001
    max_range: float = 0.04
    slip: float = 0.0005         # fraction of price per fill (entry and exit)


BASE = V("Live rules (10-min OR, long only, 2R target, breakeven at 1R)")
VARIANTS = [
    BASE,
    # one change at a time vs the live rules
    replace(BASE, name="+ shorts", shorts=True),
    replace(BASE, name="+ shorts, follow QQQ direction", shorts=True, market="qqq"),
    replace(BASE, name="+ shorts, follow QQQ + relative strength", shorts=True, market="qqq", rel_strength=True),
    replace(BASE, name="5-min OR", or_min=5),
    replace(BASE, name="15-min OR", or_min=15),
    replace(BASE, name="30-min OR", or_min=30),
    replace(BASE, name="no target, hold to 15:45", target_r=0, breakeven_r=0),
    replace(BASE, name="no target, trail 1R", target_r=0, breakeven_r=0, trail_r=1.0),
    replace(BASE, name="3R target", target_r=3.0),
    replace(BASE, name="no breakeven move", breakeven_r=0),
    replace(BASE, name="stop at range midpoint", stop="mid"),
    replace(BASE, name="in play: OR volume >= 2x usual", min_rvol=2.0),
    replace(BASE, name="entries until 11:30 only", cutoff=120),
    replace(BASE, name="no volume confirmation", vol_mult=0.0),
    # round 2 (after round 1 showed long-only ORB is a bet on the day's direction: +0.19R on QQQ up days,
    # -0.29R on down days, and that following QQQ's direction made both sides slightly positive but chop
    # (flat) days lost -0.18R): trade only with an already-moving market, and get out when it turns.
    replace(BASE, name="R2: both sides with QQQ, QQQ >= 0.25% from open", shorts=True, market="qqq", market_move=0.0025),
    replace(BASE, name="R2: both sides with QQQ, QQQ >= 0.5% from open", shorts=True, market="qqq", market_move=0.005),
    replace(BASE, name="R2: both sides with QQQ, exit when QQQ crosses VWAP", shorts=True, market="qqq", market_exit=True),
    replace(BASE, name="R2: QQQ >= 0.25% + exit on QQQ VWAP cross", shorts=True, market="qqq", market_move=0.0025,
            market_exit=True),
    replace(BASE, name="R2: QQQ >= 0.25% + VWAP exit, no target", shorts=True, market="qqq", market_move=0.0025,
            market_exit=True, target_r=0, breakeven_r=0),
    replace(BASE, name="R2: QQQ >= 0.25% + VWAP exit + relative strength", shorts=True, market="qqq",
            market_move=0.0025, market_exit=True, rel_strength=True),
    # the paper's 5-min "stocks in play" rules on this watchlist
    V("Paper-style: 5-min OR, in play, both sides, 10% ATR stop, hold to close", or_min=5, shorts=True,
      min_rvol=1.0, stop="atr", stop_atr=0.1, target_r=0, breakeven_r=0, vol_mult=0.0, max_pos=6),
]


# ------------------------------------------------------------------ data ----
def load(data_dir):
    files = sorted(glob.glob(os.path.join(data_dir, "*.npz")))
    if not files:
        raise SystemExit(f"no data in {data_dir}/ (run research_orb_data.py first)")
    raw = {}
    for f in files:
        z = np.load(f)
        raw[os.path.basename(f)[:-4]] = (list(z["dates"]), z["bars"])
    if "QQQ" not in raw:
        raise SystemExit("QQQ data missing")
    dates = raw["QQQ"][0]
    pos = {d: i for i, d in enumerate(dates)}
    data = {}
    for sym, (ds, bars) in raw.items():
        arr = np.full((len(dates), M, 5), np.nan, dtype=np.float32)
        for i, d in enumerate(ds):
            if d in pos:
                arr[pos[d]] = bars[i]
        data[sym] = fill(arr)
    return dates, data


def fill(arr):
    """Forward-fill missing minutes' prices from the last close (volume 0); a day
    with no 09:30-09:34 prints at all stays NaN and is skipped."""
    a = arr.astype(np.float64)
    close = pd.DataFrame(a[:, :, 3]).ffill(axis=1).to_numpy()
    for k in range(3):
        a[:, :, k] = np.where(np.isnan(a[:, :, k]), close, a[:, :, k])
    a[:, :, 3] = close
    a[:, :, 4] = np.nan_to_num(a[:, :, 4])
    return a


def day_stats(bars):
    """Daily open/high/low/close and 14-day ATR from minute bars (prior days only)."""
    o, h, l, c = bars[:, 0, 0], np.nanmax(bars[:, :, 1], 1), np.nanmin(bars[:, :, 2], 1), bars[:, -1, 3]
    prev_c = np.r_[np.nan, c[:-1]]
    tr = np.nanmax(np.c_[h - l, np.abs(h - prev_c), np.abs(l - prev_c)], 1)
    atr = pd.Series(tr).shift(1).rolling(LOOKBACK, min_periods=LOOKBACK).mean().to_numpy()
    return o, c, atr


# ------------------------------------------------------------ simulation ----
def candidates(v, sym, bars, qqq, qqq_vwap, qqq_open):
    """All first signals for one symbol across days -> list of dicts."""
    D = bars.shape[0]
    L = v.or_min
    o, c, atr = day_stats(bars)
    orh, orl = bars[:, :L, 1].max(1), bars[:, :L, 2].min(1)
    or_vol = bars[:, :L, 4].sum(1)
    avg_or_vol = pd.Series(or_vol).shift(1).rolling(LOOKBACK, min_periods=LOOKBACK).mean().to_numpy()
    rvol = or_vol / avg_or_vol
    minute_avg = or_vol / L
    close, vol = bars[:, :, 3], bars[:, :, 4]
    idx = np.arange(M)
    window = (idx >= L) & (idx <= v.cutoff)
    vol_ok = vol >= v.vol_mult * minute_avg[:, None]
    stock_move = close / o[:, None] - 1
    q_move = qqq[:, :, 3] / qqq_open[:, None] - 1
    out = []
    for side in ((1,) if not v.shorts else (1, -1)) if v.longs else (-1,):
        if side > 0:
            trig = close >= (orh * (1 + v.buffer))[:, None]
        else:
            trig = close <= (orl * (1 - v.buffer))[:, None]
        ok = trig & vol_ok & window[None, :]
        if v.market == "qqq":
            qc = qqq[:, :, 3]
            ok &= (qc > qqq_open[:, None]) & (qc > qqq_vwap) if side > 0 else (qc < qqq_open[:, None]) & (qc < qqq_vwap)
            if v.market_move:
                ok &= (q_move >= v.market_move) if side > 0 else (q_move <= -v.market_move)
        if v.rel_strength:
            ok &= (stock_move > q_move) if side > 0 else (stock_move < q_move)
        first = np.where(ok.any(1), ok.argmax(1), -1)
        for d in np.nonzero(first >= 0)[0]:
            if d < LOOKBACK + 1 or np.isnan(o[d]):
                continue
            rng = (orh[d] - orl[d]) / o[d]
            if not (v.min_range <= rng <= v.max_range):
                continue
            if v.min_rvol and not (rvol[d] >= v.min_rvol):
                continue
            s = int(first[d])
            if s + 1 >= FLAT_IDX:
                continue
            out.append(dict(sym=sym, day=d, side=side, sig=s, rvol=float(np.nan_to_num(rvol[d])),
                            orh=orh[d], orl=orl[d], atr=atr[d]))
    return out


def run_trade(v, t, bars, qc=None, qvwap=None):
    """Simulate one trade on its day's minute bars -> (exit minute, R) or None."""
    b = bars[t["day"]]
    e = t["sig"] + 1
    side = t["side"]
    entry = b[e, 0] * (1 + side * v.slip)
    if v.stop == "or":
        stop = t["orl"] if side > 0 else t["orh"]
    elif v.stop == "mid":
        stop = (t["orl"] + t["orh"]) / 2
    else:
        if not np.isfinite(t["atr"]) or t["atr"] <= 0:
            return None
        stop = entry - side * v.stop_atr * t["atr"]
    risk = (entry - stop) * side
    if not np.isfinite(risk) or risk <= 0:
        return None
    target = entry + side * v.target_r * risk if v.target_r else None
    best = entry
    moved_be = False
    for m in range(e, FLAT_IDX):
        bo, bh, bl = b[m, 0], b[m, 1], b[m, 2]
        if v.market_exit and m > e and (qc[m - 1] - qvwap[m - 1]) * side < 0:
            # QQQ closed the last minute on the wrong side of its VWAP: get out at this minute's open
            return m, ((bo * (1 - side * v.slip)) - entry) * side / risk
        # stop first (pessimistic)
        if (side > 0 and bl <= stop) or (side < 0 and bh >= stop):
            px = min(bo, stop) if side > 0 else max(bo, stop)
            return m, ((px * (1 - side * v.slip)) - entry) * side / risk
        if target is not None and ((side > 0 and bh >= target) or (side < 0 and bl <= target)):
            return m, v.target_r - v.slip * target / risk
        # update stops for the next bar
        best = max(best, bh) if side > 0 else min(best, bl)
        fav = (best - entry) * side
        if v.breakeven_r and not moved_be and fav >= v.breakeven_r * risk:
            stop = entry if side > 0 else entry
            moved_be = True
        if v.trail_r:
            trail = best - side * v.trail_r * risk
            stop = max(stop, trail) if side > 0 else min(stop, trail)
    px = b[FLAT_IDX, 0]
    return FLAT_IDX, ((px * (1 - side * v.slip)) - entry) * side / risk


def simulate(v, dates, data):
    qqq = data["QQQ"]
    tp = (qqq[:, :, 1] + qqq[:, :, 2] + qqq[:, :, 3]) / 3
    qv = np.cumsum(tp * qqq[:, :, 4], 1) / np.maximum(np.cumsum(qqq[:, :, 4], 1), 1)
    qopen = qqq[:, 0, 0]
    cands = []
    for sym, bars in data.items():
        if sym in ("QQQ", "SPY"):
            continue
        cands += candidates(v, sym, bars, qqq, qv, qopen)
    trades = []
    by_day = {}
    for t in cands:
        by_day.setdefault(t["day"], []).append(t)
    for d, ts in by_day.items():
        ts.sort(key=lambda t: (t["sig"], -t["rvol"]))
        open_until, taken = [], 0
        for t in ts:
            if taken >= v.max_trades:
                break
            open_until = [x for x in open_until if x > t["sig"] + 1]
            if len(open_until) >= v.max_pos:
                continue
            r = run_trade(v, t, data[t["sym"]], qqq[d, :, 3], qv[d])
            if r is None:
                continue
            exit_m, R = r
            open_until.append(exit_m)
            taken += 1
            trades.append(dict(date=dates[d], sym=t["sym"], side="long" if t["side"] > 0 else "short",
                               entry_min=t["sig"] + 1, exit_min=exit_m, R=R))
    return pd.DataFrame(trades)


# --------------------------------------------------------------- report ----
def market_days(dates, data):
    q = data["QQQ"]
    ret = q[:, -1, 3] / q[:, 0, 0] - 1
    lab = np.where(ret > 0.003, "up", np.where(ret < -0.003, "down", "flat"))
    return pd.DataFrame({"date": dates, "qqq_ret": ret, "mkt": lab})


def stats(tr):
    if tr.empty:
        return dict(n=0, avgR=0.0, totR=0.0, win=0.0, pf=0.0)
    w, l = tr.R[tr.R > 0].sum(), -tr.R[tr.R < 0].sum()
    return dict(n=len(tr), avgR=tr.R.mean(), totR=tr.R.sum(), win=(tr.R > 0).mean(), pf=w / l if l else np.inf)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="orb_data")
    ap.add_argument("--only", default="", help="comma list of variant numbers (0 = live rules)")
    ap.add_argument("--split", type=float, default=0.6, help="fraction of days used as in-sample")
    args = ap.parse_args()
    dates, data = load(args.data)
    md = market_days(dates, data)
    cut = dates[int(len(dates) * args.split)]
    print(f"{len(data) - 2} stocks, {len(dates)} days {dates[0]} .. {dates[-1]}; out-of-sample from {cut}")
    print(f"market days: {md.mkt.value_counts().to_dict()}\n")
    only = {int(x) for x in args.only.split(",") if x.strip()}
    rows = []
    for i, v in enumerate(VARIANTS):
        if only and i not in only:
            continue
        tr = simulate(v, dates, data)
        tr2 = simulate(replace(v, slip=2 * v.slip), dates, data)
        if tr.empty:
            print(f"[{i}] {v.name}: no trades"); continue
        tr = tr.merge(md, on="date")
        tr2 = tr2.merge(md, on="date")
        ins, oos = tr[tr.date < cut], tr[tr.date >= cut]
        row = dict(variant=v.name, **{f"all_{k}": x for k, x in stats(tr).items()},
                   is_avgR=stats(ins)["avgR"], oos_avgR=stats(oos)["avgR"], oos_n=len(oos),
                   up_avgR=stats(tr[tr.mkt == "up"])["avgR"], down_avgR=stats(tr[tr.mkt == "down"])["avgR"],
                   flat_avgR=stats(tr[tr.mkt == "flat"])["avgR"], cost2x_avgR=stats(tr2)["avgR"],
                   oos_cost2x_avgR=stats(tr2[tr2.date >= cut])["avgR"],
                   live_period_avgR=stats(tr[tr.date >= LIVE_START])["avgR"])
        daily = tr.groupby("date").R.sum().reindex(md.date, fill_value=0)
        row["sharpe"] = daily.mean() / daily.std() * np.sqrt(252) if daily.std() else 0
        rows.append(row)
        tr.to_csv(f"research_orb_{len(rows):02d}.csv", index=False)
        print(f"[{i}] {v.name}\n  n={row['all_n']} avgR={row['all_avgR']:+.3f} win={row['all_win']:.0%} pf={row['all_pf']:.2f} "
              f"Sharpe={row['sharpe']:.2f} | in-sample {row['is_avgR']:+.3f} out-of-sample {row['oos_avgR']:+.3f} "
              f"| up {row['up_avgR']:+.3f} down {row['down_avgR']:+.3f} flat {row['flat_avgR']:+.3f} "
              f"| 2x costs {row['cost2x_avgR']:+.3f} | since {LIVE_START} {row['live_period_avgR']:+.3f}", flush=True)
    pd.DataFrame(rows).to_csv("research_orb_summary.csv", index=False)


if __name__ == "__main__":
    main()
