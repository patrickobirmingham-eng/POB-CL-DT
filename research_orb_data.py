"""
Research data pull for ORB work: regular-session 1-minute bars for the ORB
watchlist plus QQQ and SPY, saved as one compact .npz file per symbol so the
strategy variants can be simulated offline (and re-run many times) without
fetching again.

Each file orb_data/<SYM>.npz holds:
  dates  - session dates (YYYY-MM-DD), one per row
  bars   - float32 array [days, 390, 5]: open, high, low, close, volume for
           each minute 09:30..15:59 ET (NaN where no trade printed that minute)

Data: Alpaca SIP (full-market) minute bars, split-adjusted. Read-only: fetches
market data, never places orders.

Usage: python research_orb_data.py --days 500
"""
import argparse
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from dotenv import load_dotenv

load_dotenv()

from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.data.enums import Adjustment

import config

ET = ZoneInfo("America/New_York")
OUT = "orb_data"
MINUTES = pd.date_range("2000-01-01 09:30", "2000-01-01 15:59", freq="1min").strftime("%H:%M")
MINUTE_POS = {m: i for i, m in enumerate(MINUTES)}


def fetch(client, symbols, start, end):
    req = StockBarsRequest(symbol_or_symbols=symbols, timeframe=TimeFrame.Minute, start=start, end=end,
                           feed="sip", adjustment=Adjustment.SPLIT)
    for i in range(6):
        try:
            df = client.get_stock_bars(req).df
            break
        except Exception as e:
            if i == 5:
                raise
            print(f"  retry ({type(e).__name__}: {str(e)[:100]})")
            time.sleep(2 ** i)
    if df is None or df.empty:
        return pd.DataFrame()
    df = df.reset_index()
    df["timestamp"] = pd.to_datetime(df["timestamp"]).dt.tz_convert(ET)
    return df


def to_arrays(df):
    """One symbol's minute bars -> (dates, float32 [days, 390, 5])."""
    df = df.copy()
    df["date"] = df["timestamp"].dt.strftime("%Y-%m-%d")
    df["hm"] = df["timestamp"].dt.strftime("%H:%M")
    df = df[df["hm"].isin(MINUTE_POS)]
    dates = sorted(df["date"].unique())
    dpos = {d: i for i, d in enumerate(dates)}
    arr = np.full((len(dates), len(MINUTES), 5), np.nan, dtype=np.float32)
    di = df["date"].map(dpos).to_numpy()
    mi = df["hm"].map(MINUTE_POS).to_numpy()
    arr[di, mi] = df[["open", "high", "low", "close", "volume"]].to_numpy(dtype=np.float32)
    return np.array(dates), arr


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=500, help="calendar-ish trading days back from today")
    ap.add_argument("--symbols", default="", help="comma list (default: ORB watchlist + QQQ, SPY)")
    args = ap.parse_args()
    key, secret = os.getenv("APCA_API_KEY_ID"), os.getenv("APCA_API_SECRET_KEY")
    if not key or not secret:
        raise SystemExit("Set APCA_API_KEY_ID / APCA_API_SECRET_KEY.")
    client = StockHistoricalDataClient(key, secret)
    syms = [s.strip().upper() for s in args.symbols.split(",") if s.strip()] or \
        sorted(set(config.WATCHLIST) | {"QQQ", "SPY"})
    end = datetime.now(ET) - timedelta(minutes=20)
    start = end - timedelta(days=int(args.days * 365 / 252) + 5)
    os.makedirs(OUT, exist_ok=True)
    t0 = time.time()
    for n in range(0, len(syms), 10):
        group = syms[n:n + 10]
        frames = []
        cur = start
        while cur < end:
            nxt = min(cur + timedelta(days=60), end)
            d = fetch(client, group, cur, nxt)
            if not d.empty:
                frames.append(d)
            cur = nxt
        if not frames:
            continue
        df = pd.concat(frames, ignore_index=True)
        for sym, g in df.groupby("symbol"):
            dates, arr = to_arrays(g)
            np.savez_compressed(os.path.join(OUT, f"{sym}.npz"), dates=dates, bars=arr)
        print(f"  {n + len(group)}/{len(syms)} symbols ({time.time() - t0:.0f}s)")
    print(f"done: {len(os.listdir(OUT))} files in {OUT}/")


if __name__ == "__main__":
    main()
