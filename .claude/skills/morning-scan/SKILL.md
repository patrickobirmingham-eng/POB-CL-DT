---
name: morning-scan
description: "Go through the whole market before it opens and come back with the few stocks worth watching today. Reads 500+ daily charts (the S&P 500 and the Nasdaq 100, or the user's own list), checks volume, trend, key levels and what moved since the close, and returns three with the level to watch, the price that proves it wrong, and the news. Research only: never places a trade. Use for /morning-scan, \"what should I watch today\", \"what to watch\", \"scan the market\", \"scan the stock market\", \"what's moving\", \"stocks to watch\", \"morning watchlist\", \"pre-market scan\"."
argument-hint: "[nothing, or your own tickers]"
---

# /morning-scan

500+ charts go in, three come out, so nobody has to stare at a screen all day.

## The tool

```bash
python3 "${CLAUDE_SKILL_DIR}/trader.py" scan --out .
```

If `${CLAUDE_SKILL_DIR}` isn't filled in, it's `~/.claude/skills/morning-scan/trader.py`. On Windows, type
`python` instead of `python3`. Plain Python 3.9 or newer, nothing to install, no key. It takes about 20 to 40
seconds: say you're reading the charts, then let it run.

- `--list NVDA,AAPL,TSLA` (or a text file) scans their own list instead.
- `--swing` gives levels for holding a few days. Without it, the levels are for today only.
- `--top 5` for more than three. `--skip UHS` leaves one out and brings up the next.

## 1. Run it

Run the scan with `--out .` so they get the page. `FUNNEL` says how many charts were read, how many had a setup
and how many made it. Each of the three has:

- `WHY`: what the chart is doing, in plain words;
- `WATCH`: the level that matters. Nothing happens until the price gets through it;
- `WRONG BELOW`: the price that proves the idea wrong, once it has gone through `WATCH`. Before that it means nothing, so
  it's fine if the last price is still under it;
- `ROOM TO`: twice the risk;
- `NEWS`, if the feed had any that names the company;
- `TEST IT`: the command that runs that exact trade 10,000 times.

`CLOSED` means it's a weekend or a holiday: open with that, and say which day the list is for. `NOTHING` means there was no setup. Say so. A quiet morning is a real answer, never fill the gap with a guess.

## 2. Check the three before you show them

The tool only sees prices. Search the web for each of the three and look for the things that change everything:

- **Earnings today or tomorrow.** Check the company's investor page. If that page won't load, a finance site will do, and
  say it's their estimate. If it reports before tomorrow's open, say so first: the price can jump straight past any level.
- **A buyout.** If the company has agreed to be bought, the price is pinned near the offer. Run the
  scan again with `--skip` and that ticker.
- **What moved it.** One line, with the link. If you can't find a reason, say that. Leave out headlines that aren't about
  the business.

## 3. Show them

Keep it short enough to read over coffee:

1. One line on the market (`MARKET`).
2. "I went through 510 charts. 80 had something going on. These three matter:" with the real numbers.
3. The three, each with what's happening, the level to watch, the price that proves it wrong, and the news.
4. The page: open it for them (`open "<page>"` on a Mac, `start "" "<page>"` on Windows), or give the path.
5. The next step: "Want me to run one of these 10,000 times?" That's `/simulate-trade`.

## Every morning, by itself

If they want it every morning, offer to set it up as a scheduled task in this app: weekdays at 8:30 in the morning
New York time (work out their own time), with the prompt `/morning-scan`, in the folder they're using now. Create
it only if they say yes. It runs on their computer, so the computer has to be on with the Claude app open. On days
the U.S. market is closed, the page says which day its prices are from.

## The score

It sorts charts by volume, trend, how close the price is to the level, and how much the stock moves in a day. It's
a way to put 80 charts in order. It isn't a prediction, and a high score isn't a reason to buy. If they ask whether
the setups work, run `/backtest` and show them the honest answer.

## The rules

- Never place, change or cancel a real trade, and never open, log in to or connect a brokerage. If they ask
  for that, say this pack doesn't do it, and they place their own trades.
- Never promise or suggest a profit, and never say a stock will go up or down. Show what the numbers say.
- Never tell them what they personally should buy, sell or hold, or how much of their money to use. Show the
  research, say what would prove the idea wrong, and leave the decision to them.
- Every price, date and filing comes from the tool or a page you opened today, with the link. Never from memory.
- End with one line: it's research, not financial advice.
