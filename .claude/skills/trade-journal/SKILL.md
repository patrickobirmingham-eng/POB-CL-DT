---
name: trade-journal
description: "Go through the user's own past trades and find the habit that costs them the most: by time of day, day of the week, how long they held, which stocks, and what they do right after a loss. Reads a CSV export from their broker, or trades they type in. Everything stays on their computer. Use for /trade-journal, \"analyze my trades\", \"why do I keep losing\", \"what's my worst habit\", \"import my trades\", \"trading journal\"."
argument-hint: "[a CSV of your trades, or a trade to add]"
---

# /trade-journal

The most useful data any trader has is their own, and almost nobody looks at it.

## The tool

```bash
python3 "${CLAUDE_SKILL_DIR}/../morning-scan/trader.py" journal import trades.csv
```

It's the `/morning-scan` tool. If `${CLAUDE_SKILL_DIR}` isn't filled in, it's
`~/.claude/skills/morning-scan/trader.py`. On Windows, type `python` instead of `python3`.

```bash
trader.py journal                  # the report
trader.py journal add NVDA --qty 10 --entry 141.20 --exit 143.05 --opened "2026-12-22 09:45" --closed "2026-12-22 10:30" --note "chased it"
```

## 1. Get the trades

They download the CSV from their broker's website themselves (usually under Activity, History or Statements) and drop
it in. Never log in for them or ask for a password. Importing the same file twice doesn't count anything twice.

The tool knows the usual column names. If it can't find them, look at the file, then save a **copy** with the
headings `date,symbol,side,qty,price` and import that. Keep the time of day if it's there: half of the report needs it.
Leave out options (they need different sums) and say you did. Check `IMPORTED`: if lots of rows were skipped, find
out what they were before you trust the totals.

## 2. Show them

1. The total, and how often they win.
2. **`COSTS THE MOST`:** the one habit, what it cost, and what the total would have been without it. That's the headline.
3. `PATTERN`, if it's there: losses bigger than wins usually means holding losers too long.
4. The best habit too. Something is working, and they should do more of it.
5. **One** rule to try for the next 20 trades, in their words. Not five.

Be kind and be straight. Under 30 trades, say most of it can still be luck. The totals are before fees and tax.

It's saved on their computer, in `~/.claude/day-trader/journal.json`.

## The rules

- Never place, change or cancel a real trade, and never open, log in to or connect a brokerage. If they ask
  for that, say this pack doesn't do it, and they place their own trades.
- Never promise or suggest a profit, and never say a stock will go up or down. Show what the numbers say.
- Never tell them what they personally should buy, sell or hold, or how much of their money to use. Show the
  research, say what would prove the idea wrong, and leave the decision to them.
- Every price, date and filing comes from the tool or a page you opened today, with the link. Never from memory.
- End with one line: it's research, not financial advice.
