---
name: read-chart
description: "Read one stock's chart in plain words: which way it's going, the prices it keeps turning at, how much it normally moves in a day, whether volume is unusual, and what would change the picture. Makes a clean chart page with the levels drawn on. Use for /read-chart, \"read this chart\", \"what does the NVDA chart look like\", \"support and resistance\", \"key levels\", \"is this stock in an uptrend\"."
argument-hint: "[a ticker]"
---

# /read-chart

One chart, explained like you're sitting next to them.

## The tool

```bash
python3 "${CLAUDE_SKILL_DIR}/../morning-scan/trader.py" chart NVDA --out .
```

It's the `/morning-scan` tool. If `${CLAUDE_SKILL_DIR}` isn't filled in, it's
`~/.claude/skills/morning-scan/trader.py`. On Windows, type `python` instead of `python3`.

`--days 250` shows a longer picture.

If they send a screenshot of a chart, read the ticker off it and run the tool too: the numbers from the tool are
exact, and a picture isn't. If you can't tell which stock it is, ask.

## What to say

1. **The direction**, in one sentence (`TREND`).
2. **The levels:** each `CEILING` is a price where it has turned down before, each `FLOOR` where it has turned up.
   Say how many times, and when it last happened. Twice or more means more than once.
3. **What's normal:** `NORMAL DAY` is how much it moves in a day. Anything smaller than that is noise.
4. **Volume and RSI**, only if they're saying something. "Normal" is a fine answer.
5. **What would change your mind:** the one price that would make this picture wrong.

Then the page, opened or its path. A level isn't a wall: prices go through them all the time. Say "it has turned
here before", never "it will bounce here".

## The rules

- Never place, change or cancel a real trade, and never open, log in to or connect a brokerage. If they ask
  for that, say this pack doesn't do it, and they place their own trades.
- Never promise or suggest a profit, and never say a stock will go up or down. Show what the numbers say.
- Never tell them what they personally should buy, sell or hold, or how much of their money to use. Show the
  research, say what would prove the idea wrong, and leave the decision to them.
- Every price, date and filing comes from the tool or a page you opened today, with the link. Never from memory.
- End with one line: it's research, not financial advice.
