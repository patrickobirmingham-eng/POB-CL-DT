---
name: simulate-trade
description: "Run one trade idea 10,000 times before risking a dollar. Plays the exact trade (entry, stop, target) out on shuffled pieces of the stock's own real price moves and shows how many times it won, how much it lost when it didn't, the worst cases, and what 100 in a row looks like. Works for day trades and for holding up to 60 days, betting up or down. Use for /simulate-trade, \"run this trade 10,000 times\", \"run it 10,000 times\", \"simulate this trade\", \"test this trade\", \"what are the odds on this trade\", \"Monte Carlo\"."
argument-hint: "[a ticker, or \"this trade\"]"
---

# /simulate-trade

"Run this trade 10,000 times." It plays the trade out 10,000 different ways and counts what happened.

## The tool

```bash
python3 "${CLAUDE_SKILL_DIR}/../morning-scan/trader.py" simulate NVDA --entry 141 --stop 137.50 --target 148 --hold day --out .
```

It's the `/morning-scan` tool. If `${CLAUDE_SKILL_DIR}` isn't filled in, it's
`~/.claude/skills/morning-scan/trader.py`. On Windows, type `python` instead of `python3`.

- `--hold day` means out by the close, built from about two months of 5-minute prices. `--hold 5` means up to five
  trading days, built from two years of daily prices. Up to 60.
- `--short` for betting it falls. The stop then goes above the entry and the target below.
- `--dollars 1000` (what goes into the trade), or `--shares 20`, or `--risk 50` (what they'd lose at the stop).
- `--runs` is 10,000 unless they say otherwise.
- Leave out the entry, stop or target and it uses the last price, a normal amount of room, and twice the risk.

## 1. Work out what "this trade" is

Look back in the chat. If they just ran `/morning-scan`, "this trade" is the one they're talking about: use the
exact command on its `TEST IT` line, which makes the page too, and if it isn't clear which of the three, take the first and say so. If there's
only a ticker, run it with the defaults and say what you used. Only ask if there's no stock at all.

Add `--dollars` if they've told you what they'd put in. Otherwise it's $1,000, so the numbers are easy to scale.

## 2. Run it, then show them

Lead with the answer, in this order:

1. **How often it won:** "It won 3,952 times out of 10,000."
2. **What it lost when it didn't:** the average loss, and the worst 1 in 100.
3. **What it made when it did**, and what that comes to per trade, wins and losses together.
4. **100 in a row:** the middle result, the range, and the losing streak to expect. This is the part people never
   see coming.
5. The page, opened or its path.

If there's a `NOT IN YET` line, say it in one sentence: the stock hasn't reached the entry, so the trade may never
start. On a day trade, mention `TIMING` too.

Then say it straight. If it loses on average, say so. If it's about even, say so, and don't call it a coin flip when it
loses more often than it wins. `STOP SKIPPED` is how many times
the price jumped past the stop and it lost more than planned: always mention it when it's there.

## 3. What it means

The recent trend is taken out on purpose, so a stock that had a great year doesn't make every trade look good. With
the trend out, most trades come out close to even or slightly behind, because that's what costs do. So the point
isn't the average. It's how it feels to be wrong: how often, how much, and how many times in a row.

`IF THE TREND` shows the other version, where the recent trend carries on exactly the same. Nobody knows that it will.

Offer one useful change to compare, like a wider stop or a closer target, and wait for a yes. Run it with the same
`--seed` so the two are fair to each other. Both pages are kept. Don't keep trying settings until one looks good: that's how people fool themselves.

It can't know about news, earnings or a crash worse than anything in those prices. If the company reports earnings
while the trade is open, say the simulation doesn't cover that, and offer `/earnings-check`.

## The rules

- Never place, change or cancel a real trade, and never open, log in to or connect a brokerage. If they ask
  for that, say this pack doesn't do it, and they place their own trades.
- Never promise or suggest a profit, and never say a stock will go up or down. Show what the numbers say.
- Never tell them what they personally should buy, sell or hold, or how much of their money to use. Show the
  research, say what would prove the idea wrong, and leave the decision to them.
- Every price, date and filing comes from the tool or a page you opened today, with the link. Never from memory.
- End with one line: it's research, not financial advice.
