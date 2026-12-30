#!/usr/bin/env python3
"""The Day Trader skill's tool.

It reads the market and tests ideas. It never places a trade and never connects to a brokerage: there is no
code in here that could. Plain Python 3.9 or newer, nothing to install, no API key.

  trader.py scan                                   500+ charts in, the 3 worth looking at out
  trader.py politicians --days 30                  every stock House members just reported buying
  trader.py simulate NVDA --entry 180 --stop 175 --target 190      one trade idea, run 10,000 times
  trader.py chart NVDA                             trend, levels, volume and normal daily move
  trader.py news NVDA                              what moved it: the stock, its sector or the whole market
  trader.py earnings NVDA --dates 2026-08-26,2026-05-27            how it moved on past earnings days
  trader.py backtest NVDA --setup breakout         does this setup work on years of real prices?
  trader.py size --account 5000 --risk 1 --entry 180 --stop 175    how many shares, and the most you'd lose
  trader.py paper                                  pretend trades with pretend money
  trader.py journal                                your own trades, and the habit that costs you the most
  trader.py check                                  is everything working?

Prices: Yahoo Finance's public charts. Politicians: the U.S. House Clerk's own filings.
Research and practice only. Not financial advice.
"""

import argparse
import concurrent.futures as futures
import csv
import datetime as dt
import email.utils
import gzip
import hashlib
import html
import http.client
import io
import json
import math
import os
import random
import re
import shutil
import ssl
import statistics as st
import subprocess
import sys
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.environ.get("DAY_TRADER_HOME") or os.path.join(os.path.expanduser("~"), ".claude", "day-trader")
CACHE = os.path.join(HOME, "cache")
UA = "Mozilla/5.0"
YAHOO = "https://query1.finance.yahoo.com"
HOUSE = "https://disclosures-clerk.house.gov/public_disc"
NOT_ADVICE = "Research and practice only. Not financial advice. It never places a trade."
WD = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def die(msg, code=2):
    print("ERROR           " + msg, file=sys.stderr)
    sys.exit(code)


def row(key, val=""):
    print(("%-15s %s" % (key, val)).rstrip())


def money(x, cents=True):
    s = "{:,.2f}".format(abs(x)) if cents else "{:,.0f}".format(abs(x))
    return ("-$" if x < 0 else "$") + s


def pct(x, d=1):
    return "%+.*f%%" % (d, x)


def day(d):
    return "%s %s %d" % (WD[d.weekday()], d.strftime("%b"), d.day)


# ---------------------------------------------------------------- getting data

_local = threading.local()


def _curl(url):
    """Some Macs have a Python that can't check certificates. curl always can."""
    if not shutil.which("curl"):
        die("Python can't make a secure connection and curl isn't here. Reinstall Python from python.org.")
    r = subprocess.run(["curl", "-sL", "-m", "40", "-A", UA, "-w", "\n%{http_code}", url], capture_output=True)
    body, _, code = r.stdout.rpartition(b"\n")
    return int(code or 0), body


def _connect(host):
    """Local patch: go through HTTPS_PROXY when one is set (http.client ignores it)."""
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    p = urllib.parse.urlsplit(proxy) if proxy else None
    if not p or p.scheme != "http" or not p.hostname or p.username:
        return http.client.HTTPSConnection(host, timeout=25)
    c = http.client.HTTPSConnection(p.hostname, p.port or 80, timeout=25)
    c.set_tunnel(host, 443)
    return c


def fetch(url, ttl=600, tries=3):
    """GET a page, with a small cache so asking twice doesn't download twice. Returns bytes, or None."""
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, hashlib.sha256(url.encode()).hexdigest()[:32])
    if ttl and os.path.exists(path) and time.time() - os.path.getmtime(path) < ttl:
        with open(path, "rb") as f:
            return f.read()
    u = urllib.parse.urlsplit(url)
    target = u.path + ("?" + u.query if u.query else "")
    pool = _local.__dict__.setdefault("pool", {})
    for k in range(tries):
        try:
            c = pool.get(u.netloc)
            if c is None:
                c = pool[u.netloc] = _connect(u.netloc)
            c.request("GET", target, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
            r = c.getresponse()
            body, code = r.read(), r.status
            if r.getheader("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
        except ssl.SSLError:
            pool.pop(u.netloc, None)
            code, body = _curl(url)
        except (OSError, http.client.HTTPException, zlib.error):
            pool.pop(u.netloc, None)
            code, body = 0, b""
        if code == 200:
            tmp = "%s.%d.%d" % (path, os.getpid(), threading.get_ident())
            with open(tmp, "wb") as f:
                f.write(body)
            os.replace(tmp, path)
            return body
        if code in (400, 401, 403, 404):
            return None
        time.sleep(1.5 * (k + 1) if code == 429 else 0.4 * (k + 1))
    return None


def sweep():
    """Forget downloaded prices after three days."""
    try:
        for n in os.listdir(CACHE):
            p = os.path.join(CACHE, n)
            if os.path.isfile(p) and time.time() - os.path.getmtime(p) > 3 * 86400:
                os.remove(p)
    except OSError:
        pass


class Bars:
    """One chart: dates, opens, highs, lows, closes, volumes."""

    def __init__(self, sym, meta, rows):
        self.sym, self.meta = sym, meta
        self.t = [r[0] for r in rows]
        self.o, self.h, self.l, self.c = ([r[i] for r in rows] for i in (1, 2, 3, 4))
        self.v = [r[5] for r in rows]
        self.off = meta.get("gmtoffset", -18000)
        self.name = meta.get("shortName") or meta.get("longName") or sym

    def __len__(self):
        return len(self.t)

    def date(self, i):
        return (dt.datetime(1970, 1, 1) + dt.timedelta(seconds=self.t[i] + self.off)).date()

    def clock(self, i):
        return dt.datetime(1970, 1, 1) + dt.timedelta(seconds=self.t[i] + self.off)


def clean_symbol(s):
    s = s.strip().upper().lstrip("$").replace(".", "-")
    if not re.fullmatch(r"\^?[A-Z0-9][A-Z0-9\-=]{0,14}", s):
        die("%r isn't a ticker. Use the stock's symbol, like NVDA." % s)
    return s


def bars(sym, rng="1y", interval="1d", prepost=False, ttl=900):
    url = "%s/v8/finance/chart/%s?range=%s&interval=%s%s" % (
        YAHOO, urllib.parse.quote(sym), rng, interval, "&includePrePost=true" if prepost else "")
    raw = fetch(url, ttl)
    if not raw:
        return None
    try:
        res = json.loads(raw)["chart"]["result"][0]
        q = res["indicators"]["quote"][0]
        rows = [r for r in zip(res["timestamp"], q["open"], q["high"], q["low"], q["close"], q["volume"])
                if None not in r[:5]]
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    rows = [r[:5] + (r[5] or 0,) for r in rows if min(r[1:5]) > 0]
    return Bars(sym, res["meta"], rows) if rows else None


def need(sym, rng="1y", interval="1d", least=60):
    b = bars(sym, rng, interval)
    if b is None:
        die("No prices came back for %s. Check the ticker, or try again in a minute." % sym)
    if len(b) < least:
        die("%s only has %d days of prices, and this needs at least %d." % (sym, len(b), least))
    return b


def session(meta):
    """pre, open, post or closed, right now, on this stock's exchange."""
    p, now = meta.get("currentTradingPeriod") or {}, time.time()
    for k, name in (("pre", "pre"), ("regular", "open"), ("post", "post")):
        x = p.get(k) or {}
        if x.get("start", 0) <= now < x.get("end", 0):
            return name
    return "closed"


# ---------------------------------------------------------------- the maths of a chart

def sma(x, n):
    out, s = [None] * len(x), 0.0
    for i, v in enumerate(x):
        s += v
        if i >= n:
            s -= x[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def atr(b, n=14):
    """Average true range: how many dollars the stock normally moves in a day."""
    out, a = [None] * len(b), None
    for i in range(1, len(b)):
        tr = max(b.h[i] - b.l[i], abs(b.h[i] - b.c[i - 1]), abs(b.l[i] - b.c[i - 1]))
        a = tr if a is None else a + (tr - a) / min(i, n)
        if i >= n:
            out[i] = a
    return out


def rsi(c, n=14):
    out, up, dn = [None] * len(c), 0.0, 0.0
    for i in range(1, len(c)):
        g, k = c[i] - c[i - 1], min(i, n)
        up += (max(g, 0) - up) / k
        dn += (max(-g, 0) - dn) / k
        if i >= n:
            out[i] = 100.0 if dn == 0 else 100 - 100 / (1 + up / dn)
    return out


class Study:
    """A chart with its averages worked out once."""

    def __init__(self, b):
        self.b = b
        self.s20, self.s50, self.s200 = sma(b.c, 20), sma(b.c, 50), sma(b.c, 200)
        self.atr, self.rsi, self.v20 = atr(b), rsi(b.c), sma(b.v, 20)

    def rvol(self, i):
        """Volume against the 20 days before it. 1.0 is a normal day."""
        base = self.v20[i - 1]
        return self.b.v[i] / base if base else 0.0


SETUPS = {
    "breakout": "Breaking out",
    "pullback": "Pullback in an uptrend",
    "surge": "Big move on heavy volume",
    "bounce": "Oversold bounce",
}


def setup_at(s, i, vol_norm=1.0):
    """Which setup, if any, is on this chart at the end of day i. Uses only what was known that day."""
    b = s.b
    if i < 200 or s.s200[i] is None or not s.atr[i - 1]:
        return None
    c, a = b.c[i], s.atr[i]
    hi20 = max(b.h[i - 20:i])
    chg, rv = c / b.c[i - 1] - 1, s.rvol(i) / vol_norm
    trend = c > s.s50[i] > s.s200[i]
    found = None
    if chg > 0 and c - b.c[i - 1] > 1.8 * s.atr[i - 1] and rv > 1.6:
        found = ("surge", b.h[i], (b.h[i] + b.l[i]) / 2)
    elif trend and c >= hi20 - 0.5 * a and c > s.s20[i]:
        trig = max(hi20, b.h[i])
        found = ("breakout", trig, trig - a)
    elif s.s50[i] > s.s200[i] and c > s.s200[i] and max(b.h[i - 10:i + 1]) - c > 1.5 * a \
            and min(abs(c - s.s20[i]), abs(c - s.s50[i])) < 0.7 * a and c > b.c[i - 1] and c > b.o[i]:
        found = ("pullback", b.h[i], min(b.l[i - 2:i + 1]) - 0.1 * a)
    elif s.rsi[i] < 32 and c > b.o[i] and c > b.c[i - 1]:
        found = ("bounce", b.h[i], min(b.l[i - 2:i + 1]) - 0.1 * a)
    if not found:
        return None
    kind, trig, stop = found
    if trig - stop < 0.6 * a:
        stop = trig - 0.6 * a
    if trig - stop > 2.5 * a:
        stop = trig - 2.5 * a
    return {"kind": kind, "trigger": trig, "stop": stop, "target": trig + 2 * (trig - stop)}


def levels(s, look=180):
    """Prices the stock has turned at before: up to two above, up to two below."""
    b, n = s.b, len(s.b)
    a, start = s.atr[-1], max(5, n - look)
    piv = []
    for i in range(start, n - 5):
        if b.h[i] == max(b.h[i - 5:i + 6]):
            piv.append((b.h[i], i))
        if b.l[i] == min(b.l[i - 5:i + 6]):
            piv.append((b.l[i], i))
    groups = []
    for p, i in sorted(piv):
        if groups and p - groups[-1][0][0] < 0.8 * a:
            groups[-1].append((p, i))
        else:
            groups.append([(p, i)])
    lv = [(sum(p for p, _ in g) / len(g), len(g), max(i for _, i in g)) for g in groups]
    c = b.c[-1]
    above = sorted((x for x in lv if x[0] > c + 0.15 * a), key=lambda x: x[0] - c)
    below = sorted((x for x in lv if x[0] < c - 0.15 * a), key=lambda x: c - x[0])
    pick = lambda xs: sorted(sorted(xs[:5], key=lambda x: -x[1])[:2], key=lambda x: abs(x[0] - c))
    return [(p, k, b.date(i)) for p, k, i in pick(above)], [(p, k, b.date(i)) for p, k, i in pick(below)]


# ---------------------------------------------------------------- pages

CSS = """
:root{color-scheme:light;--plane:#f9f9f9;--s:#fff;--ink:#191919;--ink2:#666;--grid:#e7e7e7;--axis:#c2c2c2;
--ring:rgba(11,11,11,.10);--accent:#257de0;--wash:rgba(37,125,224,.10);--up:#009e86;--down:#c9302c;--chip:#eef4fc}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--plane:#0b0b0b;--s:#191919;--ink:#efefef;--ink2:#9c9c9c;
--grid:#303030;--axis:#474747;--ring:rgba(255,255,255,.10);--accent:#338ced;--wash:rgba(51,140,237,.14);--up:#1db5a0;
--down:#d9444a;--chip:#1c2836}}
*{box-sizing:border-box}body{margin:0;background:var(--plane);color:var(--ink);
font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1180px;margin:0 auto;padding:40px 24px 56px}h1{font-size:34px;line-height:1.15;margin:0 0 6px;letter-spacing:-.02em}
h2{font-size:20px;margin:36px 0 12px}p{margin:0 0 10px}.sub{color:var(--ink2);margin-bottom:26px}
.card{background:var(--s);border:1px solid var(--ring);border-radius:14px;padding:20px}
.grid{display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(320px,1fr))}
.tiles{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));margin:0 0 20px}
.tile{background:var(--s);border:1px solid var(--ring);border-radius:12px;padding:14px 16px}
.tile b{display:block;font-size:26px;font-weight:650;line-height:1.2;letter-spacing:-.01em}.tile span{color:var(--ink2);font-size:14px}
.hero{font-size:64px;font-weight:700;line-height:1;letter-spacing:-.03em}.herosub{font-size:20px;margin:8px 0 22px}
.tick{font-size:26px;font-weight:700;letter-spacing:-.01em}.co{color:var(--ink2);font-size:14px}
.chip{display:inline-block;background:var(--chip);border-radius:99px;padding:3px 10px;font-size:13px;font-weight:600;margin:8px 0 6px}
table{border-collapse:collapse;width:100%;font-size:15px}th{text-align:left;color:var(--ink2);font-weight:500;font-size:13px}
th,td{padding:9px 10px 9px 0;border-bottom:1px solid var(--grid);vertical-align:top}
.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}th.n{text-align:right}
.scroll{overflow-x:auto}.small{font-size:13px;color:var(--ink2)}a{color:var(--accent)}
.up::before{content:"\\25B2 ";color:var(--up);font-size:.75em}.dn::before{content:"\\25BC ";color:var(--down);font-size:.75em}
ul{padding-left:18px;margin:8px 0}li{margin:3px 0}svg{display:block;width:100%;height:auto}svg text{fill:var(--ink2);font-size:11px}
.foot{margin-top:36px;padding-top:16px;border-top:1px solid var(--grid);color:var(--ink2);font-size:14px}
.funnel{display:flex;gap:10px;align-items:baseline;flex-wrap:wrap;margin:0 0 24px;color:var(--ink2)}
.funnel b{font-size:30px;color:var(--ink);letter-spacing:-.02em}
#tip{position:fixed;pointer-events:none;background:var(--ink);color:var(--s);padding:6px 9px;border-radius:7px;font-size:13px;
line-height:1.35;opacity:0;transition:opacity .08s;z-index:9;white-space:pre}
"""

JS = """
(function(){var t=document.getElementById('tip');function at(e){var n=e.target.closest&&e.target.closest('[data-t]');
if(!n){t.style.opacity=0;return}t.textContent=n.getAttribute('data-t');t.style.opacity=1;
var x=Math.min(e.clientX+14,innerWidth-t.offsetWidth-8),y=Math.max(8,e.clientY-t.offsetHeight-12);t.style.left=x+'px';t.style.top=y+'px'}
document.addEventListener('mousemove',at);document.addEventListener('mouseleave',function(){t.style.opacity=0})})();
"""

E_ = html.escape
ME = '%s "%s"' % ("python" if os.name == "nt" else "python3", os.path.abspath(__file__))


def write_page(out, name, title, sub, body, source):
    os.makedirs(out, exist_ok=True)
    path = os.path.abspath(os.path.join(out, name))
    foot = "<div class=foot><p>%s</p><p>%s</p></div>" % (E_(source), E_(NOT_ADVICE))
    with open(path, "w", encoding="utf-8") as f:
        f.write("<!DOCTYPE html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,"
                "initial-scale=1'><title>%s</title><style>%s</style></head><body><main><h1>%s</h1><p class=sub>%s</p>%s%s"
                "</main><div id=tip></div><script>%s</script></body></html>" % (E_(title), CSS, E_(title), sub, body, foot, JS))
    row("PAGE", path)
    row("OPEN IT", 'open "%s"   (Windows: start "" "%s")' % (path, path))
    return path


def tile(value, label):
    return "<div class=tile><b>%s</b><span>%s</span></div>" % (E_(str(value)), E_(label))


def nice(lo, hi, n=4):
    step = 10 ** math.floor(math.log10(max(hi - lo, 1e-9) / n))
    for m in (1, 2, 2.5, 5, 10):
        if (hi - lo) / (step * m) <= n:
            step *= m
            break
    x, out = math.ceil(lo / step) * step, []
    while x <= hi + 1e-9:
        out.append(x)
        x += step
    return out


def label_price(x):
    return "{:,.0f}".format(x) if x >= 1000 else "%.0f" % x if x >= 100 and x == int(x) else "%.2f" % x if x < 20 else "%g" % round(x, 1)


def spread(ys, gap=14, lo=8, hi=1e9):
    """Move labels apart so they never sit on top of each other."""
    order = sorted(range(len(ys)), key=lambda i: ys[i])
    out, last = list(ys), lo - gap
    for i in order:
        out[i] = last = max(ys[i], last + gap)
    over = out[order[-1]] - hi if order else 0
    if over > 0:
        last = hi + gap
        for i in reversed(order):
            out[i] = last = min(out[i], last - gap)
    return out


def candles(b, lines=(), n=90, w=560, h=300, avg=None):
    """A candlestick chart. Hollow candles closed up, filled ones closed down."""
    k0 = max(0, len(b) - n)
    idx = range(k0, len(b))
    lo = min([b.l[i] for i in idx] + [p for p, *_ in lines])
    hi = max([b.h[i] for i in idx] + [p for p, *_ in lines])
    pad = (hi - lo) * 0.05 or 1
    lo, hi = lo - pad, hi + pad
    L, R, T, B = 4, 104 if lines else 48, 8, 22
    pw, ph = w - L - R, h - T - B
    X = lambda i: L + (i - k0 + 0.5) * pw / len(idx)
    Y = lambda p: T + (hi - p) / (hi - lo) * ph
    o = ["<svg viewBox='0 0 %d %d' role=img aria-label='%s daily chart, last %d days'>" % (w, h, E_(b.sym), len(idx))]
    for g in nice(lo, hi):
        o.append("<line x1=%d x2=%.1f y1=%.1f y2=%.1f stroke='var(--grid)'/>" % (L, w - R, Y(g), Y(g)))
        if not lines:
            o.append("<text x=%.1f y=%.1f>%s</text>" % (w - R + 6, Y(g) + 4, label_price(g)))
    seen = None
    for i in idx:
        m = b.date(i)
        if seen is not None and m.month != seen and X(i) < w - R - 24:
            o.append("<text x=%.1f y=%d>%s</text>" % (X(i), h - 6, m.strftime("%b")))
        seen = m.month
    if avg:
        pts = " ".join("%.1f,%.1f" % (X(i), Y(avg[i])) for i in idx if avg[i] and lo < avg[i] < hi)
        o.append("<polyline points='%s' fill=none stroke='var(--accent)' stroke-width=2 stroke-linejoin=round opacity=.75 />" % pts)
    cw = max(1.6, pw / len(idx) * 0.62)
    for i in idx:
        up = b.c[i] >= b.o[i]
        col = "var(--up)" if up else "var(--down)"
        y0, y1 = Y(max(b.o[i], b.c[i])), Y(min(b.o[i], b.c[i]))
        tip = "%s\nOpen %.2f  High %.2f\nLow %.2f  Close %.2f" % (day(b.date(i)), b.o[i], b.h[i], b.l[i], b.c[i])
        o.append("<g data-t='%s'><rect x=%.1f y=%d width=%.1f height=%.1f fill=transparent /><line x1=%.1f x2=%.1f y1=%.1f y2=%.1f "
                 "stroke='%s'/><rect x=%.1f y=%.1f width=%.1f height=%.1f fill='%s' stroke='%s'/></g>" % (
                     E_(tip), X(i) - pw / len(idx) / 2, T, pw / len(idx), ph, X(i), X(i), Y(b.h[i]), Y(b.l[i]), col,
                     X(i) - cw / 2, y0, cw, max(1, y1 - y0), "var(--s)" if up else col, col))
    ly = spread([Y(p) for p, *_ in lines], 15, 12, h - B)
    for (p, name, *_), yy in zip(lines, ly):
        o.append("<line x1=%d x2=%.1f y1=%.1f y2=%.1f stroke='var(--ink2)' stroke-width=1.5 stroke-dasharray='6 4'/>" % (
            L, w - R, Y(p), Y(p)))
        o.append("<text x=%.1f y=%.1f style='fill:var(--ink)'>%s %s</text>" % (w - R + 6, yy + 4, E_(name), label_price(round(p, 2))))
    return "".join(o) + "</svg>"


# ---------------------------------------------------------------- the morning scan

def universe(arg):
    with open(os.path.join(HERE, "universe.json"), encoding="utf-8") as f:
        u = json.load(f)
    if not arg:
        return u["stocks"], u["what"]
    if os.path.exists(arg):
        with open(arg, encoding="utf-8") as f:
            syms = re.findall(r"[A-Za-z][A-Za-z.\-]{0,6}", f.read())
    else:
        syms = arg.split(",")
    known = {s[0]: s for s in u["stocks"]}
    syms = list(dict.fromkeys(clean_symbol(s) for s in syms))
    return [known.get(s, [s, s, "Other"]) for s in syms], "your list"


def premarket(symbols):
    """Latest price for each symbol, before-hours included, and when it's from."""
    out = {}
    for k in range(0, len(symbols), 20):
        raw = fetch("%s/v7/finance/spark?symbols=%s&range=1d&interval=5m&includePrePost=true" % (
            YAHOO, ",".join(symbols[k:k + 20])), 120)
        try:
            for r in json.loads(raw or b"{}")["spark"]["result"]:
                x = r["response"][0]
                pts = [(t, c) for t, c in zip(x.get("timestamp") or [], x["indicators"]["quote"][0].get("close") or []) if c]
                if pts:
                    out[r["symbol"]] = pts[-1] + (x["meta"].get("regularMarketTime", 0),)
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    return out


def headlines(sym, n=6, name=None):
    raw = fetch("https://feeds.finance.yahoo.com/rss/2.0/headline?s=%s&region=US&lang=en-US" % urllib.parse.quote(sym), 600)
    out = []
    try:
        for it in ET.fromstring(raw or b"<x/>").iter("item"):
            when = email.utils.parsedate_to_datetime(it.findtext("pubDate"))
            out.append((when, (it.findtext("title") or "").strip(), (it.findtext("link") or "").split("?")[0]))
    except (ET.ParseError, TypeError, ValueError):
        pass
    if name:
        # The feed mixes in stories about other companies. Keep the ones that name this one.
        word = next((w for w in re.findall(r"[A-Za-z]{3,}", name) if w.lower() not in ("the", "inc", "first", "american", "united")), sym)
        out = [x for x in out if re.search(r"\b%s\b|\b%s" % (re.escape(sym), re.escape(word)), x[1], re.I if len(sym) > 3 else 0)]
    return sorted(out, key=lambda x: x[0], reverse=True)[:n]


def market_volume(day_):
    """How busy the whole market was that day (1.0 is normal). Holidays and half days are quiet for everyone."""
    spy = bars("SPY", "1y")
    if spy is None or spy.date(len(spy) - 1) != day_:
        return 1.0
    return Study(spy).rvol(len(spy) - 1) or 1.0


def volume_words(rv, market):
    """rv is this stock's volume against its own normal, market is everyone else's."""
    if market < 0.7 or market > 1.4:
        rel = rv / market
        return "Volume was %.1f times normal, on a %s day when the rest of the market did %.1f. %s." % (
            rv, "quiet" if market < 1 else "busy", market,
            "So it was busier than most" if rel >= 1.2 else "So it did about the same as everyone else" if rel >= 0.8 else "So it was quieter than most")
    if rv >= 0.8:
        return "Volume was %.1f times normal%s." % (rv, "" if rv >= 1.2 else ", so nothing unusual there")
    return "Volume was light (%.1f times normal), which makes the move less convincing." % rv


def score(s, i, su, rv, rank):
    """0 to 100: how much is going on here, and how close it is. It's a sorting rule, not a prediction."""
    b, a, c = s.b, s.atr[i], s.b.c[i]
    vol = min(rv, 3) / 3 * 30
    trend = 5 * (c > s.s20[i]) + 5 * (c > s.s50[i]) + 5 * (s.s50[i] > s.s200[i]) + 10 * rank
    near = 25 * (1 - min(max(su["trigger"] - c, 0) / (1.5 * a), 1))
    m = a / c * 100
    move = 20 * min(m / 2.5, 1) if m <= 6 else 12
    return {"volume": vol, "trend": trend, "closeness": near, "movement": move}


def why(s, i, su, rv, market, ret3):
    b, a = s.b, s.atr[i]
    chg = (b.c[i] / b.c[i - 1] - 1) * 100
    say = {
        "breakout": "It closed %s its highest price of the last month (%s)." % (
            "above" if b.c[i] > max(b.h[i - 20:i]) else "right under", money(max(b.h[i - 20:i]))),
        "pullback": "It's in an uptrend, dipped back to its average price, and just turned up again.",
        "surge": "It jumped %s in one day, about %.1f times its normal daily move." % (
            pct(chg), (b.c[i] - b.c[i - 1]) / s.atr[i - 1]),
        "bounce": "It's been sold hard (RSI %.0f) and just had its first up day." % s.rsi[i],
    }[su["kind"]]
    out = [say]
    out.append(volume_words(rv, market))
    out.append("It normally moves about %s a day (%.1f%%)." % (money(a), a / b.c[i] * 100))
    out.append("%s over the last 3 months." % pct(ret3 * 100, 0))
    return out


def closed(d):
    """Weekends and the days the U.S. stock market is shut."""
    if d.weekday() > 4:
        return True
    y, nth = d.year, lambda m, wd, n: dt.date(d.year, m, 1) + dt.timedelta(days=(wd - dt.date(d.year, m, 1).weekday()) % 7 + 7 * (n - 1))
    g = y % 19
    c, e = y // 100, y % 100
    h = (19 * g + c - c // 4 - (c - (c + 8) // 25 + 1) // 3 + 15) % 30
    k = (32 + 2 * (c % 4) + 2 * (e // 4) - h - e % 4) % 7
    m = (g + 11 * h + 22 * k) // 451
    easter = dt.date(y, (h + k - 7 * m + 114) // 31, (h + k - 7 * m + 114) % 31 + 1)
    may31 = dt.date(y, 5, 31)
    out = {nth(1, 0, 3), nth(2, 0, 3), easter - dt.timedelta(days=2), may31 - dt.timedelta(days=may31.weekday()), nth(9, 0, 1), nth(11, 3, 4)}
    for mo, da in ((1, 1), (6, 19), (7, 4), (12, 25)):
        x = dt.date(y, mo, da)
        # A Saturday holiday moves to Friday (except New Year's Day), a Sunday one to Monday.
        out.add(x + dt.timedelta(days=1) if x.weekday() == 6 else x - dt.timedelta(days=1) if x.weekday() == 5 and mo != 1 else x)
    return d in out


def next_open(meta, last):
    """The next day the market is open after the last close on the chart, for the title."""
    now = (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) + dt.timedelta(seconds=meta.get("gmtoffset", -18000)))
    d = now.date()
    if d <= last or now.hour >= 16:
        d += dt.timedelta(days=1)
    while closed(d):
        d += dt.timedelta(days=1)
    return d


def cmd_scan(a):
    t0 = time.time()
    stocks, what = universe(a.list)
    print("Reading %d charts (%s)..." % (len(stocks), what), file=sys.stderr)
    with futures.ThreadPoolExecutor(12) as ex:
        got = dict(zip([s[0] for s in stocks], ex.map(lambda s: bars(s[0]), stocks)))
    spy, qqq, vix = (bars(x) for x in ("SPY", "QQQ", "^VIX"))
    if spy is None or sum(1 for b in got.values() if b) < 0.6 * len(stocks):
        die("Most charts didn't come back from Yahoo Finance. It may be limiting requests: try again in a few minutes.")
    last = spy.date(-1)
    index = [next((b for b in (bars(x), alt) if b and b.date(-1) == last), None) for x, alt in (("^GSPC", spy), ("^NDX", qqq))]
    sp, nd = (pct((b.c[-1] / b.c[-2] - 1) * 100) if b else "?" for b in index)
    skip = {clean_symbol(x) for x in a.skip.split(",")} if a.skip else set()
    studies = {}
    for sym, b in got.items():
        if b and len(b) >= 210 and b.date(len(b) - 1) == last:
            studies[sym] = Study(b)
    rv = {k: s.rvol(len(s.b) - 1) for k, s in studies.items()}
    # Holidays and half days are quiet for everyone, so volume is measured against the whole market's.
    norm = (st.median([x for x in rv.values() if x]) if len(rv) >= 100 else Study(spy).rvol(len(spy) - 1)) or 1.0
    ret = {k: s.b.c[-1] / s.b.c[-64] - 1 for k, s in studies.items()}
    order = sorted(ret, key=ret.get)
    rank = {k: n / max(1, len(order) - 1) for n, k in enumerate(order)}
    info = {s[0]: s for s in stocks}
    cands = []
    for k, s in studies.items():
        i = len(s.b) - 1
        if k in skip or s.b.c[i] < a.min_price or st.mean(s.b.v[-20:]) * s.b.c[i] < 2e7:
            continue
        su = setup_at(s, i, norm)
        if su and not a.swing:
            # For a trade that's over by the close, a whole day's range is too much rope: use 40% of it.
            su["stop"] = max(su["stop"], su["trigger"] - 0.4 * s.atr[i])
            su["target"] = su["trigger"] + 2 * (su["trigger"] - su["stop"])
        if su:
            parts = score(s, i, su, rv[k] / norm, rank[k])
            cands.append({"sym": k, "s": s, "su": su, "rv": rv[k], "parts": parts, "score": sum(parts.values())})
    cands.sort(key=lambda x: -x["score"])
    # The close-up: anything that has already moved before the open.
    short = cands[:40]
    live = premarket([c["sym"] for c in short]) if short else {}
    for c in short:
        p = live.get(c["sym"])
        close, at = c["s"].b.c[-1], c["s"].atr[-1]
        c["pre"] = None
        if p and p[0] > p[2] + 60 and p[1] > 0:
            gap = p[1] - close
            c["pre"] = (p[1], gap / close * 100, p[0])
            if p[1] > c["su"]["trigger"] + at:
                c["score"] -= 25
                c["note"] = "It has already run past the level before the open, so the easy part may be gone."
            elif p[1] < c["su"]["stop"]:
                c["score"] -= 60
                c["note"] = "It has already dropped through the line that says the idea is wrong."
            else:
                c["score"] += max(-10, min(10, gap / at * 10))
    short.sort(key=lambda x: -x["score"])
    picks, used = [], set()
    for c in short:
        sector = info[c["sym"]][2]
        if sector in used and len({info[x["sym"]][2] for x in short}) >= a.top:
            continue
        picks.append(c)
        used.add(sector)
        if len(picks) == a.top:
            break
    above50 = sum(1 for s in studies.values() if s.b.c[-1] > s.s50[-1]) / max(1, len(studies)) * 100
    state, when = session(spy.meta), next_open(spy.meta, last)
    row("SCANNED", "%d charts · %s · prices through %s%s" % (
        len(studies), what, day(last), " (today, still trading)" if state == "open" else ""))
    row("MARKET", "S&P 500 %s · Nasdaq 100 %s · VIX %.1f · %.0f%% of these stocks are above their 50-day average" % (
        sp, nd, vix.c[-1] if vix else 0, above50))
    row("LEVELS FOR", "holding up to 10 days" if a.swing else "%s only, out by the close (add --swing for a few days)" % day(when))
    if state != "open" and last < when and (when - last).days > 1:
        row("CLOSED", "the market isn't open again until %s, so this is the list for that day" % day(when))
    row("FUNNEL", "%d charts -> %d with a setup -> %d worth a look" % (len(studies), len(cands), len(picks)))
    if not picks:
        row("NOTHING", "No setups today. That's a real answer: some mornings there's nothing worth watching.")
    cards = []
    for n, c in enumerate(picks, 1):
        s, su, k = c["s"], c["su"], c["sym"]
        i, name = len(s.b) - 1, info[k][1]
        reasons = why(s, i, su, c["rv"], norm, ret[k])
        news = headlines(k, 3, name)
        print("\n%d. %s · %s · %s · score %.0f/100" % (n, k, name, SETUPS[su["kind"]], c["score"]))
        row("   LAST", "%s (%s)%s" % (money(s.b.c[i]), pct((s.b.c[i] / s.b.c[i - 1] - 1) * 100), (
            " · since the close: %s (%s)" % (money(c["pre"][0]), pct(c["pre"][1]))) if c["pre"] else ""))
        for r in reasons:
            row("   WHY", r)
        if c.get("note"):
            row("   CAREFUL", c["note"])
        row("   WATCH", "%s is the level that matters. Above it, the idea is on" % money(su["trigger"]))
        row("   WRONG BELOW", "%s, once it has gone through %s" % (money(su["stop"]), money(su["trigger"])))
        row("   ROOM TO", "%s (twice the risk)" % money(su["target"]))
        for w, t, u in news:
            row("   NEWS", "%s · %s · %s" % (w.strftime("%b %d"), t, u))
        row("   TEST IT", "%s simulate %s --entry %.2f --stop %.2f --target %.2f --hold %s --out ." % (
            ME, k, su["trigger"], su["stop"], su["target"], "10" if a.swing else "day"))
        lines = [(su["target"], "Room to"), (su["trigger"], "Watch"), (su["stop"], "Wrong")]
        cards.append("<div class=card><div class=tick>%s</div><div class=co>%s · %s</div><span class=chip>%s</span>%s<ul>%s</ul>"
                     "<table><tr><td>Last price<td class=n>%s <span class='%s'>%s</span>%s<tr><td>Level to watch<td class=n>%s"
                     "<tr><td>Wrong below, once it's through<td class=n>%s<tr><td>Room to<td class=n>%s</table>%s</div>" % (
                         k, E_(name), E_(info[k][2]), SETUPS[su["kind"]], candles(s.b, lines, 70, 420, 250, s.s50),
                         "".join("<li>%s</li>" % E_(r) for r in reasons + ([c["note"]] if c.get("note") else [])),
                         money(s.b.c[i]), "up" if s.b.c[i] >= s.b.c[i - 1] else "dn", pct((s.b.c[i] / s.b.c[i - 1] - 1) * 100),
                         "<tr><td>Since the close<td class=n>%s <span class='%s'>%s</span>" % (
                             money(c["pre"][0]), "up" if c["pre"][1] >= 0 else "dn", pct(c["pre"][1])) if c["pre"] else "",
                         money(su["trigger"]), money(su["stop"]), money(su["target"]),
                         "".join("<p class=small><a href='%s'>%s</a> · %s</p>" % (E_(u), E_(t), w.strftime("%b %d")) for w, t, u in news[:2])))
    rest = [c for c in short if c not in picks][:12]
    if rest:
        print()
        row("ALSO CLOSE", ", ".join("%s (%s, %.0f)" % (c["sym"], SETUPS[c["su"]["kind"]].lower(), c["score"]) for c in rest))
    row("TOOK", "%d second%s" % (max(1, round(time.time() - t0)), "" if round(time.time() - t0) <= 1 else "s"))
    if a.out:
        funnel = "<div class=funnel><b>%d</b> charts read <b>%d</b> had a setup <b>%d</b> worth a look</div>" % (len(studies), len(cands), len(picks))
        mood = "<div class=tiles>%s%s%s%s</div>" % (
            tile(sp, "S&P 500, last session"), tile(nd, "Nasdaq 100, last session"),
            tile("%.1f" % vix.c[-1] if vix else "?", "VIX (the market's nerves: under 20 is calm)"),
            tile("%.0f%%" % above50, "of stocks above their 50-day average"))
        also = "<h2>Also close</h2><div class='card scroll'><table><tr><th>Stock<th>Setup<th class=n>Last<th class=n>Watch<th class=n>Score</tr>%s</table></div>" % "".join(
            "<tr><td><b>%s</b> %s<td>%s<td class=n>%s<td class=n>%s<td class=n>%.0f" % (
                c["sym"], E_(info[c["sym"]][1]), SETUPS[c["su"]["kind"]], money(c["s"].b.c[-1]), money(c["su"]["trigger"]), c["score"]) for c in rest) if rest else ""
        write_page(a.out, "morning-scan-%s.html" % when.isoformat(), "What to watch, %s" % day(when),
                   "Prices through %s. The blue line is the 50-day average." % day(last),
                   funnel + mood + "<div class=grid>%s</div>" % "".join(cards) + also,
                   "Prices and headlines: Yahoo Finance. The score sorts charts by volume, trend, closeness to the level and size of "
                   "the daily move. It doesn't predict anything.")
    row("NOTE", NOT_ADVICE)


# ---------------------------------------------------------------- what politicians reported

def _stream(v):
    i = v.find(b"stream")
    if i < 0:
        return b""
    head, d = v[:i], v[i + 6:v.rfind(b"endstream")]
    d = d[2:] if d[:2] == b"\r\n" else d[1:] if d[:1] in (b"\r", b"\n") else d
    if b"FlateDecode" in head:
        try:
            return zlib.decompressobj().decompress(d)
        except zlib.error:
            return b""
    return b"" if b"Filter" in head else d


def _cmap(s):
    m = {}
    for block in re.findall(rb"beginbfchar(.*?)endbfchar", s, re.S):
        for a, c in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            m[int(a, 16)] = bytes.fromhex(c.decode()).decode("utf-16-be", "ignore")
    for block in re.findall(rb"beginbfrange(.*?)endbfrange", s, re.S):
        for a, z, c in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            for k in range(int(a, 16), int(z, 16) + 1):
                m[k] = chr(int(c, 16) + k - int(a, 16))
    return m


_NUM = rb"([-\d.]+)\s+"
_TOK = re.compile(rb"/(\w+)\s+[-\d.]+\s+Tf|" + _NUM * 6 + rb"Tm|" + _NUM * 2 + rb"T[dD]\b|(BT)\b|<([0-9A-Fa-f]+)>\s*Tj|\[(.*?)\]\s*TJ", re.S)


def pdf_lines(raw):
    """The text of a House filing, line by line, with where each piece sits across the page."""
    ob = {int(m.group(1)): m.group(2) for m in re.finditer(rb"(\d+) 0 obj\b(.*?)\bendobj", raw, re.S)}
    fonts = {}
    for v in ob.values():
        for name, ref in re.findall(rb"/(F\d+)\s+(\d+) 0 R", v):
            u = re.search(rb"/ToUnicode\s+(\d+) 0 R", ob.get(int(ref), b""))
            if u:
                fonts[name] = _cmap(_stream(ob.get(int(u.group(1)), b"")))
    seen = set()
    for v in ob.values():
        s = _stream(v)
        if b"Tj" not in s and b"TJ" not in s:
            continue
        x = y = 0.0
        f = {}
        for m in _TOK.finditer(s):
            if m.group(1):
                f = fonts.get(m.group(1), {})
            elif m.group(2):
                x, y = float(m.group(6)), float(m.group(7))
            elif m.group(8):
                x, y = x + float(m.group(8)), y + float(m.group(9))
            elif m.group(10):
                x = y = 0.0
            else:
                h = m.group(11) or b"".join(re.findall(rb"<([0-9A-Fa-f]+)>", m.group(12) or b""))
                t = "".join(f.get(int(h[i:i + 4], 16), "") for i in range(0, len(h) - 3, 4))
                if t:
                    seen.add((round(y, 1), round(x, 2), t))
    out = {}
    for y, x, t in sorted(seen):
        out.setdefault(y, []).append((x, t))
    return [out[y] for y in sorted(out)]


COLS = (("owner", 50), ("asset", 104), ("type", 315), ("date", 400), ("told", 473), ("amount", 558), ("gains", 666))
OWNER = {"SP": "spouse", "JT": "joint", "DC": "child", "": "self"}


def parse_filing(raw):
    """Every transaction in one filing. An empty list means it's a scan of a paper form, or locked."""
    out, cur, tail = [], None, None
    for line in pdf_lines(raw):
        cell = {}
        for x, t in line:
            col = "id"
            for name, left in COLS:
                if x >= left:
                    col = name
            cell[col] = cell.get(col, "") + t
        cell = {k: v.strip() for k, v in cell.items()}
        if re.fullmatch(r"\d\d/\d\d/\d{4}", cell.get("date", "")) and re.match(r"(P|S|E)\b", cell.get("type", "")):
            cur = {"owner": OWNER.get(cell.get("owner", ""), "self"), "asset": cell.get("asset", ""), "type": cell["type"],
                   "date": cell["date"], "amount": cell.get("amount", ""), "about": ""}
            out.append(cur)
            tail = "asset"
            continue
        text = cell.get("asset", "") if len(cell) == 1 or set(cell) <= {"asset", "amount", "type"} else None
        if cur is None:
            continue
        # A long description (the strike and the date on an option) runs across the other columns.
        if not cell.get("id") and cell.get("asset") and ("\0" in cell["asset"][:3] or tail == "about"):
            text = re.sub(r"\s+", " ", "".join(t for x, t in line)).strip()
        if text is None or cell.get("id") or "\0" in "".join(t for x, t in line if x < 50):
            tail = None if cell.get("id") else tail
            continue
        if "\0" in text:
            first, tail = text[0], "skip"
            if first == "D" and ":" in text and not re.match(r"\s*(SEC ID|Ticker)\b", text.split(":", 1)[1]):
                cur["about"], tail = text.split(":", 1)[1].strip(), "about"
            continue
        if cell.get("amount") and cur["amount"].endswith("-"):
            cur["amount"] += " " + cell["amount"]
        if text and tail in ("asset", "about"):
            cur[tail] = (cur[tail] + " " + text).strip()
    for r in out:
        m = re.findall(r"\(([A-Z][A-Z0-9.\-/]{0,6})\)", r["asset"])
        k = re.search(r"\[([A-Z0-9]{2})\]", r["asset"])
        r["ticker"], r["kind"] = (m[-1] if m else ""), (k.group(1) if k else "")
        r["name"] = re.sub(r"\s*\([A-Z][A-Z0-9.\-/]{0,6}\)|\s*\[[A-Z0-9]{2}\]", "", r["asset"]).strip(" -")
        nums = [int(x.replace(",", "")) for x in re.findall(r"\$([\d,]+)", r["amount"])]
        r["low"], r["high"] = (nums + nums)[:2] if nums else (0, 0)
        r["date"] = dt.datetime.strptime(r["date"], "%m/%d/%Y").date().isoformat()
    return out


def house_index(year):
    raw = fetch("%s/financial-pdfs/%dFD.zip" % (HOUSE, year), 3600)
    if not raw:
        return []
    z = zipfile.ZipFile(io.BytesIO(raw))
    text = z.read("%dFD.txt" % year).decode("utf-8-sig", "replace")
    out = []
    for r in list(csv.reader(io.StringIO(text), delimiter="\t"))[1:]:
        if len(r) >= 9 and r[4] == "P" and r[7]:
            out.append({"who": re.sub(r"\s+(Mr|Mrs|Ms|Dr)\b\.?", "", "%s %s" % (r[2], r[1])).strip(), "seat": r[5], "filed": dt.datetime.strptime(r[7], "%m/%d/%Y").date(),
                        "id": r[8], "url": "%s/ptr-pdfs/%d/%s.pdf" % (HOUSE, year, r[8])})
    return out


def options_words(xs):
    """An option isn't the same as a share, so say when that's what most of the money was in."""
    part = sum(x["high"] for x in xs if x["kind"] == "OP") / max(sum(x["high"] for x in xs), 1)
    return " (options)" if part == 1 else " (mostly options)" if part > 0.5 else ""


def plain_name(x):
    """'NVIDIA Corporation - Common Stock' reads better as 'NVIDIA Corporation'."""
    return re.sub(r"[\s,-]*(Class [A-C] )?((Common|Capital) (Stock|Shares)|Ordinary Shares?)\b.*$", "", x, flags=re.I).strip(" -,") or x


def read_filing(f):
    """Filings never change, so each one is read once and remembered. No rows means a paper form, and "locked" means that
    the House saved it so its text can't be copied. Anyone can still open that one and read it, so that's what the skill does."""
    d = os.path.join(HOME, "filings")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, f["id"] + ".json")
    try:
        with open(path, encoding="utf-8") as h:
            rows = json.load(h)
        if rows or not f["id"].startswith("20"):  # 20... was filed online, so no rows is an old save from before "locked"
            return rows
    except (OSError, ValueError):  # not read yet, or a save that got cut off
        pass
    raw = fetch(f["url"], 86400)
    if raw is None:
        return None
    rows = parse_filing(raw) or ("locked" if b"/Encrypt" in raw else [])
    remember(path, json.dumps(rows).encode())
    return rows


def remember(path, data):
    tmp = "%s.%d.%d" % (path, os.getpid(), threading.get_ident())
    with open(tmp, "wb") as h:
        h.write(data)
    os.replace(tmp, path)


def save_report(f):
    """A locked report, just as the House posted it, for Claude to open and read."""
    path = os.path.join(HOME, "filings", f["id"] + ".pdf")
    if not os.path.exists(path):
        raw = fetch(f["url"], 86400)
        if raw is None:
            return "didn't download"
        remember(path, raw)
    return path


def typed_rows(path):
    """Trades someone read off a report themselves. A House report's are remembered as that report, so it only takes once.
    The Senate's come back, to go in this list."""
    house, senate = {}, []
    for r in senate_rows(path):
        m = re.search(r"/ptr-pdfs/(\d{4})/(\d+)\.pdf", r["url"])
        if not m and r["who"] == "Sen. ":
            die("Each House row needs the report's link in 'url', and each Senate row needs a name in 'senator'. This one has neither: %s" % r)
        if m:
            house.setdefault(m.groups(), []).append({k: v for k, v in r.items() if k not in ("who", "seat", "filed", "url")})
        else:
            senate.append(r)
    os.makedirs(os.path.join(HOME, "filings"), exist_ok=True)
    for (year, i), rows in house.items():
        f = next((x for x in house_index(int(year)) if x["id"] == i), None)
        if not f:
            die("Report %s isn't in the House's list for %s. Copy the link from the LOCKED line exactly." % (i, year))
        remember(os.path.join(HOME, "filings", i + ".json"), json.dumps(rows).encode())
        row("ADDED", "%d trade%s from %s's report of %s, and remembered for next time" % (len(rows), "" if len(rows) == 1 else "s", f["who"], day(f["filed"])))
    return senate


def senate_rows(path):
    """Rows someone read off reports themselves: filed, senator, date, ticker, name, type, amount, and the rest."""
    out = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
            nums = [int(x.replace(",", "")) for x in re.findall(r"\$([\d,]+)", r.get("amount", ""))]
            try:
                filed, when = (dt.date.fromisoformat(r[k]) for k in ("filed", "date"))
            except (KeyError, ValueError):
                die("Each row needs 'filed' and 'date' as YYYY-MM-DD. This one doesn't: %s" % r)
            out.append({"who": "Sen. " + re.sub(r"^sen\w*\.?\s+", "", r.get("senator", ""), flags=re.I), "seat": "Senate", "filed": filed, "url": r.get("url", ""),
                        "owner": r.get("owner", "").lower() or "self", "date": when.isoformat(), "ticker": r.get("ticker", "").upper(),
                        "name": r.get("name", ""), "type": {"p": "P", "e": "E"}.get(r.get("type", "")[:1].lower(), "S"), "kind": r.get("kind", "ST") or "ST",
                        "amount": r.get("amount", ""), "low": (nums or [0])[0], "high": (nums or [0])[-1], "about": r.get("about", "")})
    return out


KINDS = {"ST": "stock", "OP": "options", "EF": "ETF", "ET": "ETF", "PS": "private stock", "CS": "bond", "GS": "government bond", "CT": "crypto"}


def cmd_politicians(a):
    today = dt.date.today()
    since = today - dt.timedelta(days=a.days)
    typed = typed_rows(a.add) if a.add else []
    idx = []
    for y in range(since.year, today.year + 1):
        idx += house_index(y)
    if not idx:
        die("The House Clerk's list of filings didn't load. Try again in a few minutes: %s" % HOUSE)
    idx = [f for f in idx if since <= f["filed"] <= today]
    if a.member:
        idx = [f for f in idx if a.member.lower() in f["who"].lower()]
    print("Reading %d filing%s..." % (len(idx), "" if len(idx) == 1 else "s"), file=sys.stderr)
    with futures.ThreadPoolExecutor(8) as ex:
        read = list(ex.map(read_filing, idx))
    rows, shut, paper, failed = [], [], [], []
    for f, r in zip(idx, read):
        if r is None:
            failed.append(f)
        elif r == "locked":
            shut.append(f)
        elif not r:
            paper.append(f)
        for x in r if isinstance(r, list) else ():
            rows.append(dict(x, who=f["who"], seat=f["seat"], filed=f["filed"], url=f["url"]))
    if typed:
        rows += [r for r in typed if since <= r["filed"] <= today and (not a.member or a.member.lower() in r["who"].lower())]
    for r in rows:  # filings sometimes use a company's old ticker
        r["ticker"] = {"BHGE": "BKR", "FB": "META", "SQ": "XYZ"}.get(r["ticker"], r["ticker"])
    if a.ticker:
        want = clean_symbol(a.ticker)
        rows = [r for r in rows if r["ticker"].replace(".", "-").replace("/", "-") == want]
    buys = [r for r in rows if r["type"].startswith("S" if a.sells else "P")]
    lag = lambda r: (r["filed"] - dt.date.fromisoformat(r["date"])).days
    old = [] if a.late else [r for r in buys if not -2 <= lag(r) <= 90]
    buys = [r for r in buys if r not in old] if old else buys
    verb = "sell" if a.sells else "buy"
    stock = [r for r in buys if r["ticker"] and r["kind"] in ("ST", "OP", "EF", "ET", "")]
    other = [r for r in buys if r not in stock]
    by = {}
    for r in stock:
        by.setdefault(r["ticker"].replace(".", "-").replace("/", "-"), []).append(r)
    order = sorted(by, key=lambda k: (-len({r["who"] for r in by[k]}), -sum(r["low"] + r["high"] for r in by[k])))
    who = {r["who"] for r in stock}
    where = "House and Senate" if any(r["seat"] == "Senate" for r in rows) else "House"
    row("REPORTED", "%s, last %d days (%s to %s) · %s" % (where, a.days, day(since), day(today), "newest filing %s" % day(
        max(f["filed"] for f in idx)) if idx else "no filings"))
    many = lambda n, w: "%d %s%s" % (n, w, "" if n == 1 else "s")
    row("FOUND", "%s · %s of %s · by %s" % (many(len(idx), "filing"), many(len(stock), "reported " + verb), many(len(by), "stock"), many(len(who), "politician")))
    first = order if a.out else order[:a.top]  # the page always has every stock
    with futures.ThreadPoolExecutor(8) as ex:
        prices = dict(zip(first, ex.map(lambda k: bars(k), first)))

    def also_sold(rs):
        """The same person selling the same stock within a day or two: a bigger story than the buy on its own."""
        out = {}
        for x in () if a.sells else rows:
            if x["type"].startswith("S") and any(x["who"] == r["who"] and x["ticker"] == r["ticker"] and abs(
                    (dt.date.fromisoformat(x["date"]) - dt.date.fromisoformat(r["date"])).days) <= 2 for r in rs):
                out.setdefault(x["who"], []).append(x)
        return out

    def since_trade(k, d):
        b = prices.get(k)
        if not b:
            return None
        at = [b.c[i] for i in range(len(b)) if b.date(i).isoformat() <= d]
        return (b.c[-1] / at[-1] - 1) * 100 if at else None

    short = lambda d: "%s %d" % (dt.date.fromisoformat(d).strftime("%b"), int(d[8:]))
    body, n = [], 0
    for k in first:
        rs = sorted(by[k], key=lambda r: (r["who"], r["date"]))
        people = list(dict.fromkeys(r["who"] for r in rs))
        low, high = sum(r["low"] for r in rs), sum(r["high"] for r in rs)
        dates = sorted(r["date"] for r in rs)
        mv = since_trade(k, dates[0])
        n += 1
        sold = also_sold(rs)
        if n <= a.top:
            print("\n%d. %s · %s · %d politician%s · %s to %s in all%s" % (
                n, k, plain_name(rs[0]["name"]), len(people), "" if len(people) == 1 else "s", money(low, 0), money(high, 0),
                " · %s since the first one" % pct(mv) if mv is not None else " · no price found"))
            for r in rs[:a.each]:
                row("   " + ("SOLD" if a.sells else "BOUGHT"), "%s (%s) · %s%s · %s · traded %s, reported %s (%d days later%s)%s" % (
                    r["who"], r["seat"], r["owner"], " · " + KINDS.get(r["kind"], "") if r["kind"] not in ("ST", "") else "", r["amount"], r["date"], r["filed"],
                    lag(r), ", late" if lag(r) > 45 else "", " · " + r["about"][:140] if r["about"] else ""))
            if len(rs) > a.each:
                unseen = [p for p in people if p not in {r["who"] for r in rs[:a.each]}]
                row("   AND", "%d more by %s" % (len(rs) - a.each, "the same people" if not unseen else "%s%s" % (
                    ", ".join(unseen[:8]), " and %d others" % (len(unseen) - 8) if len(unseen) > 8 else "")))
            for p, xs in sold.items():
                row("   ALSO SOLD", "%s sold %s in the same days: %s to %s%s" % (
                    p, k, money(sum(x["low"] for x in xs), 0), money(sum(x["high"] for x in xs), 0), options_words(xs)))
        body.append("<tr><td><b>%s</b><br><span class=small>%s</span><td>%s<td class=n>%s to %s<td class=n>%s<td class=n>%s<td class=n>%s" % (
            k, E_(plain_name(rs[0]["name"])[:60]), ", ".join("<a href='%s'>%s</a> <span class=small>(%s%s)</span>" % (
                E_(next(r["url"] for r in rs if r["who"] == p)), E_(p), next(r["seat"] for r in rs if r["who"] == p),
                (", spouse" if all(r["owner"] == "spouse" for r in rs if r["who"] == p) else "") + (", options" if any(
                    r["kind"] == "OP" for r in rs if r["who"] == p) else "") + (", also sold" if p in sold else "")) for p in people[:6]) + (" and %d more" % (len(people) - 6) if len(people) > 6 else ""),
            money(low, 0), money(high, 0), short(dates[0]) if dates[0] == dates[-1] else "%s to %s" % (short(dates[0]), short(dates[-1])), short(max(r["filed"] for r in rs).isoformat()),
            "<span class='%s'>%s</span>" % ("up" if mv >= 0 else "dn", pct(mv)) if mv is not None else "no price"))
    if len(order) > a.top:
        print()
        row("THE REST", "%d more stocks%s: %s" % (len(order) - a.top, ", all on the page" if a.out else "", ", ".join(order[a.top:])))
    late = {}
    for r in old:
        late.setdefault((r["who"], r["url"]), []).append(r)
    for (w, u), rs in late.items():
        ds = sorted(r["date"] for r in rs if lag(r) >= 0) or ["?"]
        row("OLD NEWS", "%s also reported %d older %s%s, traded %s to %s. Left out, because it isn't recent (add --late to see them): %s" % (
            w, len(rs), verb, "" if len(rs) == 1 else "s", ds[0], ds[-1], u))
    if other:
        row("NOT STOCKS", "%d %ss of bonds, funds and private companies, left out of the ranking" % (len(other), verb))
    if shut:
        shut.sort(key=lambda f: f["filed"], reverse=True)
        some = shut if a.member else shut[:10]
        row("LOCKED", "%s that the House saved so tools can't copy from %s, so %s trades aren't in this list yet. Anyone can open and read %s, so do that, then add the trades with --add (the skill says how):" % (
            many(len(shut), "report"), *(("it", "its", "it") if len(shut) == 1 else ("them", "their", "them"))))
        for f in some:
            row("", "%s (%s), %s: %s · %s" % (f["who"], f["seat"], f["filed"], save_report(f), f["url"]))
        if len(shut) > len(some):
            row("", "and %d older ones. Add --member and a name to get that person's." % (len(shut) - len(some)))
    if paper:
        row("ON PAPER", "%d filings are scans of paper forms, which the tool can't read. Open them to read them:" % len(paper))
        for f in paper:
            row("", "%s, %s: %s" % (f["who"], f["filed"], f["url"]))
    if failed:
        row("MISSING", "%d filings didn't download. Run it again to pick them up." % len(failed))
    if where == "House":
        row("SENATE", "Not in this list. The Senate's site doesn't let tools in: see the skill for the 2-minute way to add it.")
    row("REMEMBER", "They have up to 45 days to report, and they report a range, not the exact amount. Prices may have moved a lot since.")
    if a.out:
        tiles = "<div class=tiles>%s%s%s%s</div>" % (tile(len(stock), "reported %ss" % verb), tile(len(by), "different stocks"),
                                                    tile(len(who), "politicians"), tile("%d days" % a.days, "of filings, through %s" % day(today)))
        more = "<h2>Old trades, only reported now</h2><div class=card>%s<p class=small>Left out of the ranking, because these aren't recent.</p></div>" % "".join(
            "<p><a href='%s'>%s</a>: %d older %ss</p>" % (E_(u), E_(w), len(rs), verb) for (w, u), rs in late.items()) if late else ""
        scans = "".join("<h2>%s</h2><div class=card>%s</div>" % (title, "".join("<p><a href='%s'>%s, %s</a></p>" % (
            E_(f["url"]), E_(f["who"]), f["filed"]) for f in fs)) for title, fs in (("Locked, so not in this list yet", shut), ("Filed on paper", paper)) if fs)
        write_page(a.out, "politicians-%s.html" % today.isoformat(), "What politicians just reported %sing" % verb,
                   "%s filings from %s to %s. The most-bought stocks first. Every name links to the real filing." % (where, day(since), day(today))
                   if not a.sells else "%s filings from %s to %s." % (where, day(since), day(today)),
                   tiles + "<div class='card scroll'><table><tr><th>Stock<th>Who<th class=n>Total reported<th class=n>Traded<th class=n>Reported"
                   "<th class=n>Price since<br>the first %s</tr>%s</table></div>" % ("sale" if a.sells else "buy", "".join(body)) + more + scans,
                   "From the U.S. House Clerk's public filings (disclosures-clerk.house.gov)%s. Members report a range, not an exact amount, up to 45 days "
                   "after the trade. By law these filings can't be used for commercial purposes, other than news. Prices: Yahoo Finance." % (
                       " and Senate filings you added" if where != "House" else ""))
    row("NOTE", NOT_ADVICE)


# ---------------------------------------------------------------- one trade, 10,000 times

def fair(logs):
    """The drift to take out of a set of moves so that, on average, the price goes nowhere."""
    return math.log(st.mean(math.exp(x) for x in logs))


def moves_daily(b, keep):
    """Each past day as (open, high, low, close) against the close before it."""
    out = [tuple(math.log(x[i] / b.c[i - 1]) for x in (b.o, b.h, b.l, b.c)) for i in range(1, len(b))]
    mu = 0.0 if keep else fair(m[3] for m in out)
    return [tuple(x - mu for x in m) for m in out]


def moves_intraday(b, keep):
    """Each past session as 78 five-minute steps, so the open stays wild and lunch stays quiet."""
    days = {}
    for i in range(len(b)):
        days.setdefault(b.date(i), []).append(i)
    out = []
    for ix in days.values():
        if len(ix) < 76:
            continue
        prev, d = b.o[ix[0]], []
        for i in ix[:78]:
            d.append(tuple(math.log(x[i] / prev) for x in (b.o, b.h, b.l, b.c)))
            prev = b.c[i]
        while len(d) < 78:
            d.append((0.0, 0.0, 0.0, 0.0))
        out.append(d)
    if not keep and out:
        # Every five minutes of the day separately: a stock that tends to pop at the open shouldn't look like easy money.
        mu = [fair(d[k][3] for d in out) for k in range(78)]
        out = [[tuple(x - mu[k] for x in m) for k, m in enumerate(d)] for d in out]
    return out


def run_trade(rng, moves, intraday, runs, steps, entry, stop, target, side, slip, keep_paths=0):
    """Play the trade out `runs` times on shuffled blocks of the stock's own past moves."""
    exp, results, why_, paths = math.exp, [], [0, 0, 0], []
    n = len(moves)
    long_ = side > 0
    block = 6 if intraday else 3
    for r in range(runs):
        p, out, how, k = entry, None, 2, 0
        path = [entry] if r < keep_paths else None
        while k < steps and out is None:
            if intraday:
                chunk = moves[int(rng.random() * n)][k:k + block]
            else:
                j = int(rng.random() * n)
                chunk = [moves[(j + q) % n] for q in range(min(block, steps - k))]
            for o, h, l, c in chunk:
                k += 1
                po = p * exp(o)
                if long_:
                    if po <= stop:
                        out, how = po, 0
                    elif p * exp(l) <= stop:
                        out, how = stop, 0
                    elif po >= target:
                        out, how = po, 1
                    elif p * exp(h) >= target:
                        out, how = target, 1
                else:
                    if po >= stop:
                        out, how = po, 0
                    elif p * exp(h) >= stop:
                        out, how = stop, 0
                    elif po <= target:
                        out, how = po, 1
                    elif p * exp(l) <= target:
                        out, how = target, 1
                p *= exp(c)
                if path is not None:
                    path.append(out if out is not None else p)
                if out is not None or k >= steps:
                    break
        if out is None:
            out = p
        # Slippage: you pay a little more going in, and get a little less coming out, except at a limit order.
        cost = entry * slip + (0 if how == 1 else out * slip)
        results.append((out - entry) * side - cost)
        why_[how] += 1
        if path is not None:
            paths.append(path)
    return results, why_, paths


def fan(paths, steps, entry, stop, target, unit):
    w, h, L, R, T, B = 1080, 380, 6, 118, 10, 26
    lo, hi = min(stop, target), max(stop, target)
    for p in paths:
        lo, hi = min(lo, min(p)), max(hi, max(p))
    pad = (hi - lo) * 0.04
    lo, hi = lo - pad, hi + pad
    X = lambda k: L + k * (w - L - R) / steps
    Y = lambda p: T + (hi - p) / (hi - lo) * (h - T - B)
    o = ["<svg viewBox='0 0 %d %d' role=img aria-label='%d of the simulated trades, from the entry until each one ended'>" % (w, h, len(paths))]
    for p in paths:
        won = (p[-1] - entry) * (1 if target > entry else -1) > 0
        o.append("<polyline fill=none stroke='%s' stroke-width=1 opacity=.3 points='%s'/>" % (
            "var(--up)" if won else "var(--down)", " ".join("%.1f,%.1f" % (X(k), Y(v)) for k, v in enumerate(p))))
    lines = [(target, "Target"), (entry, "Get in"), (stop, "Stop")]
    for (p, name), y in zip(lines, spread([Y(p) for p, _ in lines], 16, 12, h - B)):
        o.append("<line x1=%d x2=%d y1=%.1f y2=%.1f stroke='var(--ink2)' stroke-width=1.5 stroke-dasharray='6 4'/>" % (L, w - R, Y(p), Y(p)))
        o.append("<text x=%d y=%.1f style='fill:var(--ink);font-size:14px'>%s %s</text>" % (w - R + 8, y + 5, name, label_price(round(p, 2))))
    o.append("<text x=%d y=%d>Get in</text><text x=%d y=%d text-anchor=end>%s</text>" % (L, h - 6, w - R, h - 6, unit))
    return "".join(o) + "</svg>"


def histogram(res, w=1080, h=300):
    """Every result as a bar: how many of the runs ended at each profit or loss."""
    lo, hi = sorted(res)[int(len(res) * 0.002)], sorted(res)[int(len(res) * 0.998)]
    step = nice(lo, hi, 36)
    size = step[1] - step[0] if len(step) > 1 else max(hi - lo, 1) / 30
    a, z = math.floor(lo / size), math.floor(hi / size)
    bins = [0] * (z - a + 1)
    for x in res:
        bins[min(max(math.floor(x / size) - a, 0), z - a)] += 1
    L, R, T, B = 52, 8, 12, 26
    top = max(bins)
    bw = (w - L - R) / len(bins)
    o = ["<svg viewBox='0 0 %d %d' role=img aria-label='How the simulated trades ended, in dollars'>" % (w, h)]
    for g in nice(0, top, 4):
        y = T + (1 - g / top) * (h - T - B)
        o.append("<line x1=%d x2=%d y1=%.1f y2=%.1f stroke='var(--grid)'/><text x=%d y=%.1f text-anchor=end>%s</text>" % (
            L, w - R, y, y, L - 8, y + 4, "{:,}".format(int(g))))
    for i, n in enumerate(bins):
        if not n:
            continue
        x, y = L + i * bw, T + (1 - n / top) * (h - T - B)
        lost = (a + i) * size < 0
        bar, bh = min(bw - 2, 24), h - B - y
        r = min(4, bh)
        o.append("<g data-t='%s'><rect x=%.1f y=%d width=%.1f height=%d fill=transparent /><path fill='%s' d='M%.1f %dV%.1fq0 -%.1f %.1f -%.1fh%.1fq%.1f 0 %.1f %.1fV%dz'/></g>" % (
            E_("%s to %s\n%s of %s runs (%.1f%%)" % (money((a + i) * size, 0), money((a + i + 1) * size, 0), "{:,}".format(n), "{:,}".format(len(res)), n / len(res) * 100)),
            x, T, bw, h - T - B, "var(--down)" if lost else "var(--up)", x + (bw - bar) / 2, h - B, y + r, r, r, r, bar - 2 * r, r, r, r, h - B))
    for g in nice(lo, hi, 8):
        if lo <= g <= hi:
            o.append("<text x=%.1f y=%d text-anchor=middle>%s</text>" % (L + (g / size - a) * bw, h - 6, money(g, 0)))
    return "".join(o) + "</svg>"


def streak(res, rng, trades=100, seqs=2000):
    """What taking this same trade 100 times in a row looks like."""
    tot, runs_ = [], []
    n = len(res)
    for _ in range(seqs):
        t, cur, worst = 0.0, 0, 0
        for _ in range(trades):
            x = res[int(rng.random() * n)]
            t += x
            cur = cur + 1 if x <= 0 else 0
            worst = max(worst, cur)
        tot.append(t)
        runs_.append(worst)
    tot.sort()
    return tot[seqs // 20], tot[seqs // 2], tot[-seqs // 20], int(st.median(runs_)), sum(1 for t in tot if t > 0) / seqs


def cmd_simulate(a):
    t0 = time.time()
    k = clean_symbol(a.symbol)
    daily = need(k, "2y", least=120)
    at = atr(daily)[-1]
    side = -1 if a.short else 1
    entry = a.entry or daily.c[-1]
    intraday = a.hold.lower() in ("day", "0", "today")
    stop = a.stop if a.stop is not None else entry - side * at * (0.4 if intraday else 1)
    target = a.target if a.target is not None else entry + 2 * (entry - stop)
    if (entry - stop) * side <= 0 or (target - entry) * side <= 0:
        die("The stop and the target are on the wrong sides. Entry %.2f, stop %.2f, target %.2f, betting it goes %s." % (
            entry, stop, target, "down (--short)" if a.short else "up"))
    if abs(entry / daily.c[-1] - 1) > 0.25:
        die("The entry (%.2f) is far from the price now (%.2f). Check the numbers." % (entry, daily.c[-1]))
    if a.runs < 100 or a.runs > 200000:
        die("--runs works from 100 to 200,000.")
    if intraday:
        src = need(k, "60d", "5m", least=78 * 10)
        steps, sets = 78, [moves_intraday(src, False), moves_intraday(src, True)]
        if len(sets[0]) < 10:
            die("Not enough full trading days of five-minute prices for %s. Try --hold 5." % k)
        based = "%d real trading days of 5-minute prices" % len(sets[0])
        held = "out by the end of the day"
    else:
        m = re.fullmatch(r"(\d+)\s*d?(ays?)?", a.hold.lower())
        if not m or not 1 <= int(m.group(1)) <= 60:
            die("--hold is 'day' for a day trade, or a number of days from 1 to 60.")
        steps, sets = int(m.group(1)), [moves_daily(daily, False), moves_daily(daily, True)]
        based = "%d real trading days, about two years" % len(sets[0])
        held = "out after %d trading day%s at the latest" % (steps, "" if steps == 1 else "s")
    risk = abs(entry - stop)
    if a.shares:
        shares = a.shares
    elif a.risk:
        shares = a.risk / risk
    else:
        shares = (a.dollars or 1000) / entry
    seed = a.seed if a.seed is not None else random.SystemRandom().randrange(10 ** 6)
    rng = random.Random(seed)
    slip = a.slippage / 100
    raw, how, paths = run_trade(rng, sets[0], intraday, a.runs, steps, entry, stop, target, side, slip, 160)
    trend, _, _ = run_trade(random.Random(seed), sets[1], intraday, a.runs, steps, entry, stop, target, side, slip)
    res = [x * shares for x in raw]
    wins, losses = [x for x in res if x > 0], [x for x in res if x <= 0]
    n, order = len(res), sorted(res)
    avg_w, avg_l = (st.mean(wins) if wins else 0.0), (st.mean(losses) if losses else 0.0)
    each = st.mean(res)
    rate = len(wins) / n * 100
    breakeven = -avg_l / (avg_w - avg_l) * 100 if avg_w - avg_l else 0
    p1 = order[int(n * 0.01)]
    bad, mid, good, lose_run, ahead = streak(res, rng)
    beyond = sum(1 for x in raw if x < -(risk + 2.5 * entry * slip))
    trate = sum(1 for x in trend if x > 0) / n * 100
    tick = "{:,}".format
    row("TRADE", "%s %s · get in %s · stop %s · target %s · %s" % (
        "Betting against" if a.short else "Buy", k, money(entry), money(stop), money(target), held))
    row("SIZE", "%s shares, %s in the trade, %s at risk if the stop works" % (
        ("%.4f" % shares).rstrip("0").rstrip(".") if shares < 100 else "%.0f" % shares, money(shares * entry), money(shares * risk)))
    row("RUNS", "%s, each on shuffled pieces of %s" % (tick(n), based))
    if abs(entry - daily.c[-1]) > 0.0005 * entry:
        row("NOT IN YET", "%s closed at %s, so there's no trade until it gets to %s. These runs start from there" % (k, money(daily.c[-1]), money(entry)))
    if intraday:
        row("TIMING", "every run gets in at the open and has the whole day. Getting in later leaves less time to reach the target")
    print()
    row("WON", "%s of %s times (%.1f%%)" % (tick(len(wins)), tick(n), rate))
    row("LOST", "%s of %s times (%.1f%%)" % (tick(len(losses)), tick(n), 100 - rate))
    row("WHEN IT WON", "%s on average" % money(avg_w))
    row("WHEN IT LOST", "%s on average" % money(avg_l))
    row("WORST 1 IN 100", "%s or worse. The single worst was %s" % (money(p1), money(order[0])) if order[0] < p1 - 0.01 else
        "%s, the most it lost in any run" % money(p1))
    row("PER TRADE", "%s on average, wins and losses together" % money(each))
    row("BREAK EVEN", "it has to win %.1f%% of the time to break even with these exits. It won %.1f%%" % (breakeven, rate))
    row("HOW IT ENDED", "hit the target %s times, hit the stop %s times, ran out of time %s times" % (tick(how[1]), tick(how[0]), tick(how[2])))
    if beyond:
        row("STOP SKIPPED", "%s times the price jumped straight past the stop, and it lost more than planned" % tick(beyond))
    else:
        row("STOP", "it held every time in these runs. On surprise news or a trading halt, a real one might not")
    row("100 IN A ROW", "the middle result is %s. 9 times in 10 it lands between %s and %s. Expect a losing streak of about %d" % (
        money(mid, 0), money(bad, 0), money(good, 0), lose_run))
    row("IF THE TREND", "of the %s keeps going exactly the same, it wins %.1f%% instead. Don't count on that" % (
        "last 60 days" if intraday else "last two years", trate))
    verdict = "It loses money on average." if each < -0.0005 * shares * entry else "It makes a little on average." if each > 0.0005 * shares * entry else "It comes out about even after costs."
    row("SO", "%s This says how the exits behave, not whether you're right about the stock." % verdict)
    row("SEED", "%d (add --seed %d to get exactly this again) · slippage %.2f%% · %.1f seconds" % (seed, seed, a.slippage, time.time() - t0))
    if a.out:
        tiles = "<div class=tiles>%s%s%s%s</div>" % (
            tile(money(avg_w), "average win"), tile(money(avg_l), "average loss"),
            tile(money(p1), "or worse, 1 time in 100" if order[0] < p1 - 0.01 else "the most it lost in any run"), tile(money(each), "per trade, all runs together"))
        facts = [("Hit the target", tick(how[1])), ("Hit the stop", tick(how[0])), ("Ran out of time", tick(how[2])),
                 ("Jumped straight past the stop", tick(beyond)), ("Has to win this often to break even", "%.1f%%" % breakeven),
                 ("Same trade 100 times in a row, middle result", money(mid, 0)),
                 ("Same trade 100 times in a row, 9 in 10 land between", "%s and %s" % (money(bad, 0), money(good, 0))),
                 ("Losing streak to expect in 100 trades", "%d in a row" % lose_run),
                 ("Wins if the recent trend keeps going exactly the same", "%.1f%%" % trate)]
        name, again = "simulate-%s.html" % k, 1
        while os.path.exists(os.path.join(a.out, name)):  # keep the last one, so two versions can be compared
            again += 1
            name = "simulate-%s-%d.html" % (k, again)
        write_page(a.out, name, "%s, run %s times" % (k, tick(n)),
                   "%s at %s, stop %s, target %s, %s. %s in the trade." % (
                       "Betting against it" if a.short else "Buy", money(entry), money(stop), money(target), held, money(shares * entry)),
                   "<div class=hero>%s wins</div><p class=herosub>and %s losses, out of %s. It wins %.0f%% of the time.</p>%s"
                   "<h2>Where the price went</h2><div class=card>%s<p class=small>The first %d runs, from the moment you get in until each one ends. "
                   "Green ended up ahead, red ended up behind.</p></div><h2>What every run made or lost</h2><div class=card>%s<p class=small>Left of zero is a loss, "
                   "right of zero is a win.</p></div><h2>The details</h2><div class=card><table>%s</table></div>" % (
                       tick(len(wins)), tick(len(losses)), tick(n), rate, tiles, fan(paths, steps, entry, stop, target, "End of the day" if intraday else "Day %d" % steps),
                       len(paths), histogram(res), "".join("<tr><td>%s<td class=n>%s" % f for f in facts)),
                   "Built from %s of %s from Yahoo Finance, shuffled in blocks, with the recent trend taken out so a good year doesn't flatter the result. "
                   "Slippage %.2f%%. If the stop and the target were both touched in the same bar, it counts as a loss. Real markets can do things that "
                   "aren't in these prices.%s" % (based, k, a.slippage, " Every run gets in at the open and has the whole day: getting in later leaves less time to reach the target." if intraday else ""))
    row("NOTE", NOT_ADVICE)


# ---------------------------------------------------------------- one chart, the news, earnings

SECTOR_ETF = {"Information Technology": "XLK", "Financials": "XLF", "Health Care": "XLV", "Consumer Discretionary": "XLY",
              "Consumer Staples": "XLP", "Energy": "XLE", "Industrials": "XLI", "Materials": "XLB", "Real Estate": "XLRE",
              "Utilities": "XLU", "Communication Services": "XLC"}


def cmd_chart(a):
    k = clean_symbol(a.symbol)
    b = need(k, "2y", least=60)
    s = Study(b)
    c, at, i = b.c[-1], s.atr[-1], len(b) - 1
    yr = range(max(0, i - 251), i + 1)
    hi, lo = max(b.h[j] for j in yr), min(b.l[j] for j in yr)
    above, below = levels(s)
    row("CHART", "%s · %s · %s on %s (%s)" % (k, b.name, money(c), day(b.date(i)), pct((c / b.c[-2] - 1) * 100)))
    if s.s200[-1]:
        up = (c > s.s50[-1]) + (s.s50[-1] > s.s200[-1]) + (c > s.s200[-1])
        row("TREND", {3: "Up. Price is above its 50-day average, and that's above its 200-day average",
                      0: "Down. Price is below its 50-day average, and that's below its 200-day average"}.get(
                          up, "Mixed. The short term and the long term disagree"))
    row("AVERAGES", " · ".join("%s-day %s (%s)" % (n, money(x[-1]), pct((c / x[-1] - 1) * 100)) for n, x in (
        (20, s.s20), (50, s.s50), (200, s.s200)) if x[-1]))
    row("THIS YEAR", "high %s (%s from here), low %s" % (money(hi), pct((hi / c - 1) * 100), money(lo)))
    row("NORMAL DAY", "it moves about %s a day (%.1f%%)" % (money(at), at / c * 100))
    row("VOLUME", volume_words(s.rvol(i), market_volume(b.date(i))))
    row("RSI", "%.0f (over 70 is stretched up, under 30 is stretched down)" % s.rsi[-1])
    for p, n, d in above:
        row("CEILING", "%s · turned there %d time%s, last on %s" % (money(p), n, "" if n == 1 else "s", d))
    for p, n, d in below:
        row("FLOOR", "%s · turned there %d time%s, last on %s" % (money(p), n, "" if n == 1 else "s", d))
    su = setup_at(s, i, market_volume(b.date(i)))
    row("SETUP", "%s: watch %s, wrong below %s" % (SETUPS[su["kind"]], money(su["trigger"]), money(su["stop"])) if su else "nothing the scan looks for right now")
    if a.out:
        lines = [(p, "Ceiling") for p, *_ in above] + [(p, "Floor") for p, *_ in below]
        tiles = "<div class=tiles>%s%s%s%s</div>" % (tile(money(c), "last price"), tile(money(at), "normal move in a day"),
                                                    tile("%.0f" % s.rsi[-1], "RSI: over 70 stretched up, under 30 stretched down"),
                                                    tile(pct((c / s.s50[-1] - 1) * 100) if s.s50[-1] else "?", "against its 50-day average"))
        write_page(a.out, "chart-%s.html" % k, "%s · %s" % (k, b.name), "Prices through %s. The blue line is the 50-day average. Point at a candle for its numbers." % day(b.date(i)),
                   tiles + "<div class=card>%s</div>" % candles(b, lines, a.days, 1080, 480, s.s50), "Prices: Yahoo Finance.")
    row("NOTE", NOT_ADVICE)


def cmd_news(a):
    k = clean_symbol(a.symbol)
    b = need(k, "1y", least=30)
    s, i = Study(b), len(b) - 1
    sector = {x[0]: x[2] for x in universe(None)[0]}.get(k)
    chg = (b.c[-1] / b.c[-2] - 1) * 100
    size = abs(b.c[-1] - b.c[-2]) / s.atr[-2]
    row("MOVE", "%s %s on %s, to %s · that's %.1f times a normal day" % (
        k, pct(chg), day(b.date(i)), money(b.c[-1]), size))
    row("VOLUME", volume_words(s.rvol(i), market_volume(b.date(i))))
    base = {}
    for name, etf in (("the market", "SPY"), ("its sector", SECTOR_ETF.get(sector or ""))):
        e = bars(etf) if etf else None
        if e and len(e) == len(b):
            base[name] = (e.c[-1] / e.c[-2] - 1) * 100
            row("SAME DAY", "%s (%s) %s" % (name, etf, pct(base[name])))
    if base:
        big = max(base.values(), key=abs)
        same = chg * big > 0 and abs(big) > abs(chg) * 0.6
        row("SO", "Mostly the whole group moving, not this stock." if same else "This is about the stock itself: the group didn't move like that." if size > 0.9
            else "A quiet, normal day for it. There may be no reason to find.")
    live = premarket([k]).get(k)
    if live and live[0] > live[2] + 60:
        row("AFTER HOURS", "%s (%s against the close)" % (money(live[1]), pct((live[1] / b.c[-1] - 1) * 100)))
    hs = headlines(k, a.count)
    for w, t, u in hs:
        row("HEADLINE", "%s · %s · %s" % (w.strftime("%b %d %H:%M UTC"), t, u))
    if not hs:
        row("HEADLINE", "none in the feed. Search the web for it.")
    row("NOTE", NOT_ADVICE)


def cmd_earnings(a):
    k = clean_symbol(a.symbol)
    b = need(k, "5y", least=60)
    s = Study(b)
    ix = {b.date(i): i for i in range(len(b))}
    gaps, moves, days = [], [], []
    row("EARNINGS", "%s · %s · how it moved on the days it reported" % (k, b.name))
    for raw in a.dates.split(","):
        m = re.fullmatch(r"\s*(\d{4}-\d\d-\d\d)\s*(:\s*(before|after))?\s*", raw)
        if not m:
            die("--dates is a list like 2026-08-26:after,2026-05-27:after (add :before if it reported before the open).")
        d, when = dt.date.fromisoformat(m.group(1)), m.group(3) or a.when
        later = [x for x in sorted(ix) if (x > d if when == "after" else x >= d)]
        if not later or ix[later[0]] < 15:
            row("SKIPPED", "%s: no prices for the day after" % d)
            continue
        i = ix[later[0]]
        gap, mv = (b.o[i] / b.c[i - 1] - 1) * 100, (b.c[i] / b.c[i - 1] - 1) * 100
        gaps.append(gap)
        moves.append(mv)
        days.append(i)
        row("   %s" % d, "opened %s, closed %s on %s" % (pct(gap), pct(mv), day(b.date(i))))
    if not moves:
        die("None of those dates had prices after them.")
    up = sum(1 for m in moves if m > 0)
    avg = st.mean(abs(m) for m in moves)
    usual = st.mean(abs(b.c[i] / b.c[i - 1] - 1) * 100 for i in range(min(days), len(b)) if i not in days)
    row("ON AVERAGE", "it moves %.1f%% on earnings, against %.1f%% on every other day over the same stretch (close to close)" % (avg, usual))
    odd = sorted((i for i in range(min(days), len(b)) if i not in days), key=lambda i: -abs(b.c[i] / b.c[i - 1] - 1))[:3]
    row("OTHER BIG DAYS", "%s. None of these were on your list of earnings dates" % ", ".join("%s on %s %d" % (
        pct((b.c[i] / b.c[i - 1] - 1) * 100), day(b.date(i)), b.date(i).year) for i in odd))
    row("DIRECTION", "up %d times, down %d. %s" % (up, len(moves) - up, "Too few to read anything into." if len(moves) < 12 else "That's not a pattern you can trade on by itself."))
    row("THE BIGGEST", "%s up, %s down" % (pct(max(max(moves), 0)), pct(min(min(moves), 0))))
    row("IN DOLLARS", "an average earnings day from here is %s either way. A stop won't protect you from it: the price jumps while the market is closed" % money(b.c[-1] * avg / 100))
    row("NOTE", NOT_ADVICE)


# ---------------------------------------------------------------- does the setup work?

HOW = {
    "breakout": "it's in an uptrend and closes near or above its highest price of the last month. Buy the next day if it gets through that high, with "
                "a stop one normal day's move below",
    "pullback": "it's in an uptrend, dips back to its average price and turns up. Buy the next day if it gets above that day's high, with a stop just "
                "under the dip",
    "surge": "it jumps almost twice its normal day on heavy volume. Buy the next day if it gets above that high, with a stop halfway down the jump",
    "bounce": "it's been sold hard (RSI under 32) and has its first up day. Buy the next day if it gets above that high, with a stop just under the low",
}


def play(s, i, su, hold, slip):
    """Day i had the setup. Buy the next day only if it gets through the level, then follow the rules."""
    b = s.b
    if i + 1 >= len(b) or b.h[i + 1] < su["trigger"]:
        return None
    buy = max(b.o[i + 1], su["trigger"])
    if buy > su["trigger"] + s.atr[i]:
        return None
    stop, target = su["stop"], buy + 2 * (buy - su["stop"])
    out, j = None, i + 1
    while j < len(b) and out is None:
        first = j == i + 1
        if not first and b.o[j] <= stop:
            out = b.o[j]
        elif b.l[j] <= stop:
            out = stop
        elif not first and b.o[j] >= target:
            out = b.o[j]
        elif b.h[j] >= target:
            out = target
        elif j - i >= hold:
            out = b.c[j]
        else:
            j += 1
    if out is None:
        return None
    return {"in": b.date(i + 1), "out": b.date(j), "buy": buy, "sell": out, "end": j,
            "ret": (out / buy - 1) * 100 - 200 * slip, "r": (out - buy) / (buy - stop)}


def cmd_backtest(a):
    syms = [clean_symbol(x) for x in a.symbols.split(",")]
    if len(syms) > 60:
        die("That's a lot of charts. 60 at a time is the most.")
    kinds = list(SETUPS) if a.setup == "all" else [a.setup]
    with futures.ThreadPoolExecutor(8) as ex:
        got = list(ex.map(lambda k: bars(k, "10y"), syms))
    trades, hold_ret, used = [], [], []
    for k, b in zip(syms, got):
        if b is None or len(b) < 320:
            row("SKIPPED", "%s: not enough price history" % k)
            continue
        s, start = Study(b), max(200, len(b) - 252 * a.years)
        used.append((k, b.date(start)))
        hold_ret.append((b.c[-1] / b.c[start] - 1) * 100)
        i = start
        while i < len(b) - 1:
            su = setup_at(s, i)
            t = play(s, i, su, a.hold, a.slippage / 100) if su and su["kind"] in kinds else None
            if t:
                trades.append(dict(t, sym=k, kind=su["kind"]))
                i = t["end"]
            i += 1
    if not used:
        die("Nothing to test.")
    row("TESTED", "%s on %s · since %s · held up to %d days" % (
        "every setup the scan uses" if a.setup == "all" else SETUPS[a.setup].lower(), ", ".join(k for k, _ in used), min(d for _, d in used), a.hold))
    for kd in kinds:
        row("THE SETUP", "%s: %s" % (SETUPS[kd].lower(), HOW[kd]))
    row("THEN", "sell at the stop, at a target twice as far away, or after %d days. %.2f%% off each way for costs" % (a.hold, a.slippage))
    if not trades:
        row("TRADES", "none. The setup never showed up, so there's nothing to learn here. Try --years 9 or more stocks.")
        return
    trades.sort(key=lambda t: t["in"])
    r = [t["ret"] for t in trades]
    w, l = [x for x in r if x > 0], [x for x in r if x <= 0]
    row("TRADES", "%d · %d won, %d lost (%.0f%%)" % (len(r), len(w), len(l), len(w) / len(r) * 100))
    row("PER TRADE", "%s on average · winners %s · losers %s" % (pct(st.mean(r), 2), pct(st.mean(w), 1) if w else "none", pct(st.mean(l), 1) if l else "none"))
    row("BEST / WORST", "%s / %s" % (pct(max(r)), pct(min(r))))
    eq, peak, dd, curve = 1.0, 1.0, 0.0, []
    if len(used) == 1:
        for t in trades:
            eq *= 1 + t["ret"] / 100
            peak = max(peak, eq)
            dd = min(dd, eq / peak - 1)
            curve.append((t["out"], eq))
        row("ALL IN", "%s if every trade used the whole pot" % pct((eq - 1) * 100))
        row("WORST DROP", "%.0f%% from a high point along the way" % (dd * 100))
        row("JUST HOLDING", "%s from buying %s on day one and doing nothing%s" % (
            pct(hold_ret[0]), used[0][0], ". Doing nothing won" if hold_ret[0] > (eq - 1) * 100 else ""))
    else:
        row("JUST HOLDING", "%s on average from buying these and doing nothing" % pct(st.mean(hold_ret)))
    half = len(r) // 2
    if half >= 5:
        row("FIRST HALF", "%s per trade" % pct(st.mean(r[:half]), 2))
        row("SECOND HALF", "%s per trade%s" % (pct(st.mean(r[half:]), 2), ". It stopped working" if st.mean(r[:half]) > 0 >= st.mean(r[half:]) else ""))
    if len(kinds) > 1:
        for kd in kinds:
            x = [t["ret"] for t in trades if t["kind"] == kd]
            if x:
                row("   " + kd, "%d trades, %.0f%% won, %s per trade" % (len(x), sum(1 for v in x if v > 0) / len(x) * 100, pct(st.mean(x), 2)))
    se = st.stdev(r) / math.sqrt(len(r)) if len(r) > 1 else 99
    row("LUCK OR NOT", "too few trades to know. Under 30 means nothing" if len(r) < 30 else
        "could easily be luck: the average is too close to zero for this many trades" if abs(st.mean(r)) < 2 * se else
        "probably not just luck, over these years. That doesn't mean it carries on" if st.mean(r) > 0 else "it loses, and it's probably not bad luck")
    for t in trades[-5:]:
        row("   RECENT", "%s %s in %s, out %s at %s (%s)" % (t["sym"], t["in"], money(t["buy"]), t["out"], money(t["sell"]), pct(t["ret"])))
    row("KEEP IN MIND", "today's winners are the stocks you know, so testing them looks better than it was at the time")
    row("NOTE", NOT_ADVICE)


def cmd_size(a):
    risk = a.account * a.risk / 100
    gap = abs(a.entry - a.stop)
    if not gap or a.account <= 0 or a.risk <= 0 or a.entry <= 0:
        die("The entry and the stop have to be different, and the account and risk above zero.")
    shares = risk / gap
    whole = math.floor(shares + 1e-9)
    capped = whole * a.entry > a.account
    if capped:
        whole = math.floor(a.account / a.entry)
    row("RISK", "%s, which is %g%% of %s" % (money(risk), a.risk, money(a.account)))
    row("SHARES", "%d (%s in all, %.0f%% of the account)%s" % (whole, money(whole * a.entry), whole * a.entry / a.account * 100, " · held back by the size of the account" if capped else ""))
    if whole == 0:
        whole = math.floor(min(shares, a.account / a.entry) * 1000) / 1000
        row("TOO BIG", "one share already risks more than that. If the broker sells part shares: %.3f shares, %s in all" % (whole, money(whole * a.entry)))
    row("IF STOPPED", "you lose about %s" % money(whole * gap))
    row("IF IT GAPS", "past the stop by as much again, you lose about %s. Stops don't work while the market is closed" % money(whole * gap * 2))
    if a.target:
        row("IF IT WORKS", "you make about %s, or %.1f times the risk" % (money(whole * abs(a.target - a.entry)), abs(a.target - a.entry) / gap))
    row("10 LOSSES", "in a row would leave %s of %s" % (money(a.account * (1 - a.risk / 100) ** 10), money(a.account)))
    if a.risk > 2:
        row("CAREFUL", "%g%% on one trade is a lot. Many people who trade for a living keep it at 1%% or less" % a.risk)
    row("NOTE", NOT_ADVICE)


# ---------------------------------------------------------------- pretend trades

def store(name, empty):
    path = os.path.join(HOME, name)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return empty


def save(name, data):
    os.makedirs(HOME, exist_ok=True)
    path = os.path.join(HOME, name)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(path + ".tmp", path)


def settle(p):
    """Has a pretend trade hit its stop or its target since it was opened? Checks every bar in between."""
    young = time.time() - p["opened"] < 50 * 86400
    b = bars(p["symbol"], "60d" if young else "2y", "5m" if young else "1d", ttl=60)
    if not b:
        return None
    for i in range(len(b)):
        if b.t[i] < p["opened"]:
            continue
        for level, how in ((p.get("stop"), "stop"), (p.get("target"), "target")):
            if level is None:
                continue
            down = (how == "stop") == (p["side"] > 0)
            if (b.l[i] <= level) if down else (b.h[i] >= level):
                p.update(closed=b.t[i], exit=min(level, b.o[i]) if down else max(level, b.o[i]), how=how)
                return b.c[-1]
    return b.c[-1]


def cmd_paper(a):
    d = store("paper.json", {"start": 10000.0, "trades": []})
    live = [p for p in d["trades"] if "exit" not in p]
    if a.do == "reset":
        if d["trades"] and not a.yes:
            die("This wipes %d pretend trades. Add --yes if that's what they want." % len(d["trades"]))
        save("paper.json", {"start": a.cash, "trades": []})
        row("RESET", "%s of pretend money" % money(a.cash))
        return
    if a.do == "open":
        k = clean_symbol(a.what or "")
        b = bars(k, "1d", "5m", ttl=30)
        if b is None:
            die("No price for %s." % k)
        price, side = a.entry or b.c[-1], -1 if a.short else 1
        if abs(price / b.c[-1] - 1) > 0.1:
            die("%.2f is far from the price now (%.2f). A pretend trade opens at a real price." % (price, b.c[-1]))
        if not a.shares or a.shares <= 0:
            die("How many shares? Add --shares 10.")
        if (a.stop and (price - a.stop) * side <= 0) or (a.target and (a.target - price) * side <= 0):
            die("The stop or the target is on the wrong side of %.2f." % price)
        cash = d["start"] + sum((p["exit"] - p["entry"]) * p["side"] * p["shares"] for p in d["trades"] if "exit" in p) - sum(p["entry"] * p["shares"] for p in live)
        if price * a.shares > cash + 0.01:
            die("That costs %s and there's %s of pretend money left." % (money(price * a.shares), money(cash)))
        p = {"id": max([x["id"] for x in d["trades"]] or [0]) + 1, "symbol": k, "side": side, "shares": a.shares, "entry": price,
             "stop": a.stop, "target": a.target, "opened": time.time(), "why": a.why or ""}
        d["trades"].append(p)
        save("paper.json", d)
        row("OPENED", "#%d pretend %s %g %s at %s%s%s" % (p["id"], "buy" if side > 0 else "short", a.shares, k, money(price),
            " · stop " + money(a.stop) if a.stop else " · no stop", " · target " + money(a.target) if a.target else ""))
        row("REMEMBER", "pretend money. Nothing was bought")
        return
    if a.do == "close":
        p = next((x for x in live if str(x["id"]) == (a.what or "").lstrip("#")), None)
        if not p:
            die("No open pretend trade with that number. Run `trader.py paper` to see them.")
        now = settle(p)
        if now is None:
            die("No price for %s right now." % p["symbol"])
        if "exit" not in p:
            p.update(closed=time.time(), exit=now, how="you closed it")
        save("paper.json", d)
        row("CLOSED", "#%d %s at %s (%s) · %s" % (p["id"], p["symbol"], money(p["exit"]), p["how"], money((p["exit"] - p["entry"]) * p["side"] * p["shares"])))
        return
    done, value = 0.0, 0.0
    for p in d["trades"]:
        now = settle(p) if "exit" not in p else None
        x = p.get("exit", now)
        if x is None:
            row("#%d" % p["id"], "%s: no price right now" % p["symbol"])
            continue
        gain = (x - p["entry"]) * p["side"] * p["shares"]
        done, value = (done + gain, value) if "exit" in p else (done, value + gain)
        row("#%d" % p["id"], "%s %g %s from %s · %s %s · %s%s" % ("long" if p["side"] > 0 else "short", p["shares"], p["symbol"], money(p["entry"]),
            "closed at" if "exit" in p else "now", money(x), money(gain), " (%s)" % p["how"] if "exit" in p else ""))
    save("paper.json", d)
    closed = [p for p in d["trades"] if "exit" in p]
    won = sum(1 for p in closed if (p["exit"] - p["entry"]) * p["side"] > 0)
    row("PRETEND MONEY", "%s, from %s (%s)" % (money(d["start"] + done + value), money(d["start"]), pct((done + value) / d["start"] * 100, 2)))
    row("SCORE", "%d closed, %d won · %d still open" % (len(closed), won, len(d["trades"]) - len(closed)) if d["trades"] else "no trades yet")
    since = min([p["opened"] for p in d["trades"]] or [time.time()])
    spy = bars("SPY", "1y")
    if spy and d["trades"]:
        at = [spy.c[i] for i in range(len(spy)) if spy.t[i] <= since] or spy.c[:1]
        row("JUST HOLDING", "the S&P 500 did %s over the same time" % pct((spy.c[-1] / at[-1] - 1) * 100, 2))


# ---------------------------------------------------------------- the journal

HEADS = {"date": ("date", "activity date", "run date", "trade date", "date/time", "time", "filled time", "exec time", "execution time"),
         "symbol": ("symbol", "ticker", "instrument", "underlying"), "side": ("side", "action", "trans code", "type", "buy/sell", "transaction type"),
         "qty": ("qty", "quantity", "shares", "filled qty", "filled"), "price": ("price", "avg price", "average price", "fill price", "exec price", "price ($)")}


def when_of(s):
    s = re.sub(r"\s+", " ", re.sub(r"\s*(E[SD]?T|as of.*)$", "", s.strip()))
    for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %I:%M %p", "%m/%d/%y %H:%M:%S"):
        try:
            return dt.datetime.strptime(s, f), True
        except ValueError:
            pass
    for f in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return dt.datetime.strptime(s, f), False
        except ValueError:
            pass
    return None, False


def read_fills(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    for n, r in enumerate(rows):
        low = [c.strip().lower() for c in r]
        at = {k: next((low.index(h) for h in hs if h in low), None) for k, hs in HEADS.items()}
        if None not in at.values():
            break
    else:
        die("Couldn't find the date, symbol, side, quantity and price columns. Save a copy with those five headings: date, symbol, side, qty, price.")
    out, skipped = [], 0
    for r in rows[n + 1:]:
        if len(r) <= max(at.values()):
            continue
        w, timed = when_of(r[at["date"]])
        side = r[at["side"]].strip().lower()
        num = lambda c: float(re.sub(r"[^\d.\-]", "", r[at[c]]) or 0)
        try:
            q, p = abs(num("qty")), num("price")
        except ValueError:
            q = p = 0
        sg = 1 if re.match(r"(b|bot|bought|buy|you bought|btc|bto)\b", side) else -1 if re.match(r"(s|sld|sold|sell|you sold|stc|sto|short)\b", side) else 0
        if not (w and q and p and sg and r[at["symbol"]].strip()):
            skipped += 1
            continue
        out.append((w, timed, r[at["symbol"]].strip().upper(), sg, q, p))
    return sorted(out, key=lambda x: x[0]), skipped


def match(fills):
    """Pair buys with sells, first in first out, into finished trades."""
    book, out = {}, []
    for w, timed, k, sg, q, p in fills:
        lots = book.setdefault(k, [])
        while q > 1e-9 and lots and lots[0][3] != sg:
            o = lots[0]
            n = min(q, o[1])
            out.append({"symbol": k, "side": o[3], "qty": n, "entry": o[2], "exit": p, "opened": o[0].isoformat(), "closed": w.isoformat(),
                        "timed": timed and o[4], "pl": (p - o[2]) * o[3] * n, "note": ""})
            o[1] -= n
            q -= n
            if o[1] <= 1e-9:
                lots.pop(0)
        if q > 1e-9:
            lots.append([w, q, p, sg, timed])
    return out, sum(len(v) for v in book.values())


def cmd_journal(a):
    j = store("journal.json", [])
    if a.do == "import":
        fills, skipped = read_fills(a.what or die("Which file? trader.py journal import trades.csv"))
        new, still = match(fills)
        key = lambda t: (t["symbol"], t["opened"], t["closed"], round(t["qty"], 4), round(t["pl"], 2))
        have = {key(t) for t in j}
        fresh = [t for t in new if key(t) not in have]
        j = sorted(j + fresh, key=lambda t: t["closed"])
        save("journal.json", j)
        row("IMPORTED", "%d finished trades from %d buys and sells · %d were already there · %d still open · %d other rows skipped" % (
            len(fresh), len(fills), len(new) - len(fresh), still, skipped))
    elif a.do == "add":
        if not (a.what and a.qty and a.entry and a.exit and a.opened):
            die("A trade needs: journal add NVDA --qty 10 --entry 180 --exit 184 --opened '2026-12-22 09:45' [--closed '...'] [--short] [--note '...']")
        o, timed = when_of(a.opened)
        c, t2 = when_of(a.closed or a.opened)
        if not o or not c:
            die("Write times like 2026-12-22 09:45.")
        sg = -1 if a.short else 1
        j.append({"symbol": clean_symbol(a.what), "side": sg, "qty": a.qty, "entry": a.entry, "exit": a.exit, "opened": o.isoformat(), "closed": c.isoformat(),
                  "timed": timed and t2, "pl": (a.exit - a.entry) * sg * a.qty, "note": a.note or ""})
        save("journal.json", sorted(j, key=lambda t: t["closed"]))
        row("ADDED", "%s, %s" % (j[-1]["symbol"], money(j[-1]["pl"])))
        return
    if not j:
        row("JOURNAL", "empty. Import a CSV from your broker, or add a trade")
        return
    pl = [t["pl"] for t in j]
    w, l = [x for x in pl if x > 0], [x for x in pl if x <= 0]
    row("TRADES", "%d finished · %d won, %d lost (%.0f%%) · %s to %s" % (len(j), len(w), len(l), len(w) / len(j) * 100, j[0]["closed"][:10], j[-1]["closed"][:10]))
    row("TOTAL", "%s, before fees and tax" % money(sum(pl)))
    row("AVERAGE", "winners %s · losers %s" % (money(st.mean(w)) if w else "none", money(st.mean(l)) if l else "none"))
    for t in j:
        t["o"], t["c"] = dt.datetime.fromisoformat(t["opened"]), dt.datetime.fromisoformat(t["closed"])
    groups = {"stock": {}, "day": {}, "time": {}, "held for": {}, "after a loss": {}}
    for n, t in enumerate(sorted(j, key=lambda t: t["o"])):
        held = t["c"] - t["o"]
        put = lambda g, k: groups[g].setdefault(k, []).append(t["pl"])
        put("stock", t["symbol"])
        put("day", WD[t["o"].weekday()])
        if t["timed"]:
            hr = t["o"].hour + t["o"].minute / 60
            put("time", "the first half hour" if 9.5 <= hr < 10 else "10 to noon" if hr < 12 and hr >= 10 else "noon to 2" if 12 <= hr < 14 else "2 to the close" if 14 <= hr < 16 else "outside market hours")
        put("held for", "under 10 minutes" if t["timed"] and held < dt.timedelta(minutes=10) else "the same day" if held < dt.timedelta(days=1) and t["o"].date() == t["c"].date() else
            "2 to 7 days" if held <= dt.timedelta(days=7) else "over a week")
        if t["timed"]:
            hot = any(x["pl"] < 0 and dt.timedelta(0) <= t["o"] - x["c"] <= dt.timedelta(minutes=30) for x in j if x is not t)
            put("after a loss", "opened within 30 minutes of a loss" if hot else "every other trade")
    worst = []
    for g, d in groups.items():
        for k, xs in sorted(d.items(), key=lambda kv: sum(kv[1]))[:6 if g == "stock" else 9]:
            row("   " + g, "%s: %d trade%s, %.0f%% won, %s" % (k, len(xs), "" if len(xs) == 1 else "s", sum(1 for x in xs if x > 0) / len(xs) * 100, money(sum(xs))))
            if len(xs) >= 5 and sum(xs) < 0 and k != "every other trade":
                worst.append((sum(xs), g, k, len(xs)))
    if worst:
        x = min(worst)
        row("COSTS THE MOST", "%s (%s): %s over %d trades. Without those, the total would be %s" % (x[2], x[1], money(x[0]), x[3], money(sum(pl) - x[0])))
    if w and l and -st.mean(l) > 1.3 * st.mean(w):
        row("PATTERN", "the average loss is %.1f times the average win. Losers are being held longer than winners are" % (-st.mean(l) / st.mean(w)))
    if len(j) < 30:
        row("KEEP IN MIND", "under 30 trades, most of this can still be luck")
    row("NOTE", NOT_ADVICE)


# ---------------------------------------------------------------- is it working?

def cmd_check(a):
    skills = ("morning-scan", "politician-trades", "simulate-trade", "read-chart", "why-moving", "earnings-check", "backtest",
              "position-size", "bear-case", "paper-trade", "trade-journal")
    root = os.path.dirname(HERE)
    have = [k for k in skills if os.path.exists(os.path.join(root, k, "SKILL.md"))]
    row("SKILLS", "%d of 11 installed%s" % (len(have), "" if len(have) == 11 else " · missing: " + ", ".join(k for k in skills if k not in have)))
    b = bars("SPY", "1y", ttl=0)
    row("PRICES", "OK, through %s" % day(b.date(len(b) - 1)) if b else "Yahoo Finance didn't answer. Check the internet connection, or try again in a minute")
    y = dt.date.today().year
    f = house_index(y) or house_index(y - 1)
    row("POLITICIANS", "OK, newest filing %s" % max(x["filed"] for x in f) if f else "the House Clerk's site didn't answer. Try again in a minute")
    good = len(have) == 11 and b and f
    row("READY" if good else "NOT YET", "Start a new Code chat and type /morning-scan" if good else "Fix the line above, then run this again")
    sys.exit(0 if good else 1)


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except AttributeError:
            pass
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True, metavar="command")

    def cmd(name, fn, text):
        x = sub.add_parser(name, help=text, description=text)
        x.set_defaults(fn=fn)
        return x

    x = cmd("scan", cmd_scan, "500+ charts in, the 3 worth looking at out")
    x.add_argument("--top", type=int, default=3)
    x.add_argument("--swing", action="store_true", help="levels for holding a few days, instead of just today")
    x.add_argument("--list", help="your own tickers (NVDA,AAPL,...) or a file of them")
    x.add_argument("--skip", help="tickers to leave out, like one that's being bought")
    x.add_argument("--min-price", type=float, default=5)
    x.add_argument("--out", help="folder for the page")
    x = cmd("politicians", cmd_politicians, "every stock House members just reported buying")
    x.add_argument("--days", type=int, default=30, help="how far back the reports go")
    x.add_argument("--member", help="only this name")
    x.add_argument("--ticker", help="only this stock")
    x.add_argument("--sells", action="store_true", help="what they sold instead")
    x.add_argument("--late", action="store_true", help="include trades more than 90 days old when they were reported")
    x.add_argument("--add", "--senate", dest="add", help="a CSV of trades you read off a report yourself, House or Senate")
    x.add_argument("--top", type=int, default=25)
    x.add_argument("--each", type=int, default=6, help="trades listed per stock")
    x.add_argument("--out", help="folder for the page")
    x = cmd("simulate", cmd_simulate, "one trade idea, run 10,000 times")
    x.add_argument("symbol")
    x.add_argument("--entry", type=float, help="price you'd get in at (default: the last price)")
    x.add_argument("--stop", type=float, help="price you'd give up at (default: 40%% of a normal day's move, or a whole one if you hold for days)")
    x.add_argument("--target", type=float, help="price you'd take the win at (default: twice the risk)")
    x.add_argument("--short", action="store_true", help="betting it falls")
    x.add_argument("--hold", default="day", help="'day' to be out by the close, or a number of days")
    x.add_argument("--dollars", type=float, help="how much goes into the trade (default: $1,000)")
    x.add_argument("--shares", type=float)
    x.add_argument("--risk", type=float, help="dollars you'd lose if the stop is hit")
    x.add_argument("--runs", type=int, default=10000)
    x.add_argument("--slippage", type=float, default=0.03, help="percent lost each way")
    x.add_argument("--seed", type=int)
    x.add_argument("--out", help="folder for the page")
    x = cmd("chart", cmd_chart, "trend, levels, volume and normal daily move")
    x.add_argument("symbol")
    x.add_argument("--days", type=int, default=120)
    x.add_argument("--out", help="folder for the page")
    x = cmd("news", cmd_news, "what moved it")
    x.add_argument("symbol")
    x.add_argument("--count", type=int, default=8)
    x = cmd("earnings", cmd_earnings, "how it moved on past earnings days")
    x.add_argument("symbol")
    x.add_argument("--dates", required=True, help="2026-08-26:after,2026-05-27:after")
    x.add_argument("--when", choices=("before", "after"), default="after")
    x = cmd("backtest", cmd_backtest, "does this setup work on years of real prices?")
    x.add_argument("symbols", help="NVDA or NVDA,AAPL,MSFT")
    x.add_argument("--setup", choices=tuple(SETUPS) + ("all",), default="all")
    x.add_argument("--years", type=int, default=5)
    x.add_argument("--hold", type=int, default=10)
    x.add_argument("--slippage", type=float, default=0.03)
    x = cmd("size", cmd_size, "how many shares, and the most you'd lose")
    for n in ("--account", "--entry", "--stop"):
        x.add_argument(n, type=float, required=True)
    x.add_argument("--risk", type=float, default=1, help="percent of the account")
    x.add_argument("--target", type=float)
    x = cmd("paper", cmd_paper, "pretend trades with pretend money")
    x.add_argument("do", nargs="?", choices=("status", "open", "close", "reset"), default="status")
    x.add_argument("what", nargs="?")
    for n in ("--shares", "--entry", "--stop", "--target"):
        x.add_argument(n, type=float)
    x.add_argument("--short", action="store_true")
    x.add_argument("--why")
    x.add_argument("--cash", type=float, default=10000)
    x.add_argument("--yes", action="store_true")
    x = cmd("journal", cmd_journal, "your own trades, and the habit that costs you the most")
    x.add_argument("do", nargs="?", choices=("report", "import", "add"), default="report")
    x.add_argument("what", nargs="?")
    for n in ("--qty", "--entry", "--exit"):
        x.add_argument(n, type=float)
    x.add_argument("--opened")
    x.add_argument("--closed")
    x.add_argument("--short", action="store_true")
    x.add_argument("--note")
    cmd("check", cmd_check, "is everything working?")
    a = p.parse_args()
    sweep()
    a.fn(a)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except BrokenPipeError:
        sys.exit(0)
