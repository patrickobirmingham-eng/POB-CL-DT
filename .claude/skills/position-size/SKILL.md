---
name: position-size
description: "Work out how many shares to buy so one bad trade can't wreck the account: from the account size, what they're willing to lose, the entry and the stop. Shows the loss if the stop works, the loss if it doesn't, and what ten losses in a row would do. Use for /position-size, \"how many shares should I buy\", \"how much should I put in\", \"position sizing\", \"what's my risk on this\"."
argument-hint: "[account size, entry and stop]"
---

# /position-size

The one calculation that decides whether a losing streak is annoying or the end.

## The tool

```bash
python3 "${CLAUDE_SKILL_DIR}/../morning-scan/trader.py" size --account 5000 --risk 1 --entry 201.30 --stop 199.07 --target 205.76
```

It's the `/morning-scan` tool. If `${CLAUDE_SKILL_DIR}` isn't filled in, it's
`~/.claude/skills/morning-scan/trader.py`. On Windows, type `python` instead of `python3`.

`--risk` is the percent of the account they'd lose if the stop is hit. `--target` is optional.

You need the account size, the entry and the stop. Take the entry and stop from the trade you've been talking about.
If they haven't said how much they'd risk, show 1% and 0.5% side by side: that's a common range, and it's their
choice. Never pick it for them, and never ask for their brokerage login or a screenshot of their account number.

## Show them

- the number of shares, and what it costs in all;
- what they lose if the stop works, and what they lose if the price jumps past it (`IF IT GAPS`). Both, every time;
- what ten losses in a row would leave. `/simulate-trade` says how likely a streak like that is.

If `SHARES` says it's held back by the account, the trade is bigger than the money they have. If one share is already
too much, say that plainly: the trade doesn't fit the account.

If they day trade in a U.S. margin account, look up the current day trading and margin rules on finra.org before you
say anything about minimums. Those rules have been changing, so never state them from memory.

## The rules

- Never place, change or cancel a real trade, and never open, log in to or connect a brokerage. If they ask
  for that, say this pack doesn't do it, and they place their own trades.
- Never promise or suggest a profit, and never say a stock will go up or down. Show what the numbers say.
- Never tell them what they personally should buy, sell or hold, or how much of their money to use. Show the
  research, say what would prove the idea wrong, and leave the decision to them.
- Every price, date and filing comes from the tool or a page you opened today, with the link. Never from memory.
- End with one line: it's research, not financial advice.
