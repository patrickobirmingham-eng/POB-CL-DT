"""
Research: day-trading approaches other than ORB on the ORB watchlist's minute bars
(from research_orb_data.py), judged the same way as the ORB variants: last 40% of
days held out, QQQ up / down / flat days separately, doubled costs.

Variants (fixed before running):
  NOISE  - noise-area momentum (momentum_strategy.py rules, as live on QQQ) on each
           stock with its own 14-day bands: checks every 30 min 10:00-15:30, long above
           the band, short below, exit back through band/VWAP, flat at 15:45.
  ROTATE - market-neutral: at the ranking time, score each stock by its return
           minus QQQ's (since the open, or since the previous close); long 3 and
           short 3 (momentum: long the leaders; reversal: long the laggards), equal
           dollars, enter at the next minute's open, exit at 15:45.
Returns are in % of each position's notional after costs (slippage per fill).
A day's P&L = sum of its trades' returns x 1/6 (six equal slots).

Usage: python research_daytrade_alts.py [--data orb_data]
"""
import argparse
import warnings

import numpy as np
import pandas as pd

from research_orb_variants import load, market_days, FLAT_IDX, LIVE_START

warnings.filterwarnings("ignore", category=RuntimeWarning)
LOOKBACK = 14
CHECKS = list(range(30, 361, 30))     # minute indexes 10:00 .. 15:30 (decide on the bar ending then)
SLOTS = 6


def noise_trades(sym, b, slip):
    """Noise-area momentum on one stock -> list of (day, side, ret)."""
    D = b.shape[0]
    o = b[:, 0, 0]
    prev_c = np.r_[np.nan, b[:-1, -1, 3]]
    move = np.abs(b[:, :, 3] / o[:, None] - 1)
    sigma = pd.DataFrame(move).shift(1).rolling(LOOKBACK, min_periods=LOOKBACK).mean().to_numpy()
    tp = (b[:, :, 1] + b[:, :, 2] + b[:, :, 3]) / 3
    vwap = np.cumsum(tp * b[:, :, 4], 1) / np.maximum(np.cumsum(b[:, :, 4], 1), 1)
    out = []
    for d in range(LOOKBACK + 1, D):
        if not np.isfinite(prev_c[d]) or not np.isfinite(sigma[d, 0]):
            continue
        hi, lo = max(o[d], prev_c[d]), min(o[d], prev_c[d])
        pos, entry = 0, 0.0
        for t in CHECKS:
            k = t - 1
            px, s, vw = b[d, k, 3], sigma[d, k], vwap[d, k]
            up, dn = hi * (1 + s), lo * (1 - s)
            fill = b[d, t, 0]
            if pos > 0 and px < max(up, vw) or pos < 0 and px > min(dn, vw):
                out.append((d, pos, (fill * (1 - pos * slip) - entry) * pos / entry))
                pos = 0
            if pos == 0:
                side = 1 if px > up else (-1 if px < dn else 0)
                if side:
                    pos, entry = side, fill * (1 + side * slip)
        if pos:
            fill = b[d, FLAT_IDX, 0]
            out.append((d, pos, (fill * (1 - pos * slip) - entry) * pos / entry))
    return [(sym, *x) for x in out]


def rotate_trades(data, rank_min, base, mode, slip, n=3):
    """Market-neutral long/short rotation -> list of (sym, day, side, ret)."""
    q = data["QQQ"]
    syms = [s for s in data if s not in ("QQQ", "SPY")]
    D = q.shape[0]
    out = []
    for d in range(1, D):
        k = rank_min - 1

        def ret(b):
            ref = b[d, 0, 0] if base == "open" else b[d - 1, -1, 3]
            return b[d, k, 3] / ref - 1

        qr = ret(q)
        scores = []
        for s in syms:
            b = data[s]
            r = ret(b)
            if np.isfinite(r) and np.isfinite(b[d, rank_min, 0]) and np.isfinite(b[d, FLAT_IDX, 0]):
                scores.append((r - qr, s))
        if len(scores) < 2 * n:
            continue
        scores.sort()
        laggards, leaders = [s for _, s in scores[:n]], [s for _, s in scores[-n:]]
        longs, shorts = (leaders, laggards) if mode == "momentum" else (laggards, leaders)
        for side, group in ((1, longs), (-1, shorts)):
            for s in group:
                b = data[s]
                entry = b[d, rank_min, 0] * (1 + side * slip)
                exit_ = b[d, FLAT_IDX, 0] * (1 - side * slip)
                out.append((s, d, side, (exit_ - entry) * side / entry))
    return out


def run(name, fn, dates, md, cut):
    rows = {}
    for label, slip in (("1x", 0.0005), ("2x", 0.001)):
        tr = pd.DataFrame(fn(slip), columns=["sym", "day", "side", "ret"])
        tr["date"] = [dates[i] for i in tr.day]
        tr = tr.merge(md, on="date")
        daily = (tr.groupby("date").ret.sum() / SLOTS).reindex(md.date, fill_value=0.0)
        rows[label] = (tr, daily)
    tr, daily = rows["1x"]
    _, daily2 = rows["2x"]

    def sharpe(x):
        return x.mean() / x.std() * np.sqrt(252) if x.std() else 0.0

    dmk = md.set_index("date").mkt
    oos = daily[daily.index >= cut]
    months = daily.groupby(daily.index.str[:7]).sum()
    res = dict(name=name, n=len(tr), avg_ret=tr.ret.mean(), win=(tr.ret > 0).mean(),
               total=daily.sum(), sharpe=sharpe(daily), is_sharpe=sharpe(daily[daily.index < cut]),
               oos_sharpe=sharpe(oos), oos_total=oos.sum(), cost2x_sharpe=sharpe(daily2),
               oos_cost2x_total=daily2[daily2.index >= cut].sum(),
               up=daily[dmk[daily.index] == "up"].mean(), down=daily[dmk[daily.index] == "down"].mean(),
               flat=daily[dmk[daily.index] == "flat"].mean(), months_pos=(months > 0).mean(),
               live_period=daily[daily.index >= LIVE_START].sum())
    print(f"{name}\n  trades {res['n']}, avg {res['avg_ret']:+.3%}/trade, win {res['win']:.0%} | total {res['total']:+.1%}, "
          f"Sharpe {res['sharpe']:.2f} (in-sample {res['is_sharpe']:.2f}, out-of-sample {res['oos_sharpe']:.2f}, "
          f"OOS {res['oos_total']:+.1%}) | per day: up {res['up']:+.3%} down {res['down']:+.3%} flat {res['flat']:+.3%} "
          f"| 2x costs: Sharpe {res['cost2x_sharpe']:.2f}, OOS {res['oos_cost2x_total']:+.1%} "
          f"| months positive {res['months_pos']:.0%} | since {LIVE_START} {res['live_period']:+.1%}", flush=True)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="orb_data")
    ap.add_argument("--split", type=float, default=0.6)
    args = ap.parse_args()
    dates, data = load(args.data)
    md = market_days(dates, data)
    cut = dates[int(len(dates) * args.split)]
    print(f"{len(data) - 2} stocks, {len(dates)} days {dates[0]} .. {dates[-1]}; out-of-sample from {cut}\n"
          f"Returns: % of position notional after costs; daily P&L = sum of trade returns / {SLOTS} slots.\n")
    stocks = [s for s in data if s not in ("QQQ", "SPY")]
    results = [run("NOISE: noise-area momentum on each stock, both sides",
                   lambda slip: [t for s in stocks for t in noise_trades(s, data[s], slip)], dates, md, cut)]
    for rank_min, tl in ((30, "10:00"), (60, "10:30")):
        for base in ("open", "prev close"):
            for mode in ("momentum", "reversal"):
                results.append(run(f"ROTATE {mode}: rank at {tl} on return since {base} vs QQQ, long 3 / short 3",
                                   lambda slip, r=rank_min, b=base, m=mode: rotate_trades(data, r, b, m, slip),
                                   dates, md, cut))
    print("\nPass rule: out-of-sample Sharpe >= 0.75 and positive, positive average on up AND down days, "
          "still positive out-of-sample with doubled costs, and positive in >= 60% of months.")
    for r in results:
        ok = (r["oos_sharpe"] >= 0.75 and r["oos_total"] > 0 and r["up"] > 0 and r["down"] > 0
              and r["oos_cost2x_total"] > 0 and r["months_pos"] >= 0.6)
        print(f"- {r['name']}: {'PASSES' if ok else 'does not pass'}")
    pd.DataFrame(results).to_csv("research_daytrade_alts.csv", index=False)


if __name__ == "__main__":
    main()
