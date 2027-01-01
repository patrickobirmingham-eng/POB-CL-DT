---
name: earnings-check
description: "Before a company reports earnings: find the exact date and time, show how the stock really moved on its past earnings days against a normal day, and what that means for someone holding it. Use for /earnings-check, \"when does NVDA report\", \"earnings this week\", \"how does Tesla move on earnings\", \"should I worry about earnings\"."
argument-hint: "[a ticker, or \"this week\"]"
---

# /earnings-check

Earnings are when a stock can jump 10% while the market is closed and a stop does nothing. So check first.

## The tool

```bash
python3 "${CLAUDE_SKILL_DIR}/../morning-scan/trader.py" earnings NVDA --dates 2026-11-17:after,2026-08-26:after,2026-05-20:after
```

It's the `/morning-scan` tool. If `${CLAUDE_SKILL_DIR}` isn't filled in, it's
`~/.claude/skills/morning-scan/trader.py`. On Windows, type `python` instead of `python3`.

## 1. Find the dates, live

Never use a date from memory. Look on the company's investor relations page:

- **the next one:** the date, and whether it's before the open or after the close. If the company hasn't confirmed it
  yet, sites will show a guess: say it's a guess. If two sites disagree, give both;
- **the last eight:** the date of each results press release, and before or after. Eight is plenty.

If the investor page won't load, search for the company's results press releases: each one has its date, and usually the
time of the call. Pass the past ones as `--dates`, each with `:before` or `:after`. After the close means the move is on the next
trading day, and the tool handles that.

For "this week", search for this week's earnings calendar, list the big names by day with before or after, confirm
the ones they care about on the company's page, then offer to run the tool on any of them.

## 2. Show them

1. When it reports, with the link.
2. How much it usually moves on earnings against every other day (`ON AVERAGE`), and the biggest one each way.
3. What that is in dollars from today's price (`IN DOLLARS`).
4. What people expect this time: the revenue and profit estimates, and the one or two things everyone's watching,
   with links.

If they asked whether to worry, look at `OTHER BIG DAYS` too. If the biggest jumps had nothing to do with earnings, say so,
and find out what they were.

Eight past reports is a tiny sample. It tells you how **big** the jump tends to be. It tells you nothing about which
way.

## The rules

- Never place, change or cancel a real trade, and never open, log in to or connect a brokerage. If they ask
  for that, say this pack doesn't do it, and they place their own trades.
- Never promise or suggest a profit, and never say a stock will go up or down. Show what the numbers say.
- Never tell them what they personally should buy, sell or hold, or how much of their money to use. Show the
  research, say what would prove the idea wrong, and leave the decision to them.
- Every price, date and filing comes from the tool or a page you opened today, with the link. Never from memory.
- End with one line: it's research, not financial advice.
