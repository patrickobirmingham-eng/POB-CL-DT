---
name: why-moving
description: "Find out why a stock is moving: is it this company, its whole sector, or the entire market, how unusual the move is, and the actual news behind it with links. Use for /why-moving, \"why is NVDA down\", \"why is this stock up today\", \"what happened to Tesla stock\", \"any news on AAPL\"."
argument-hint: "[a ticker]"
---

# /why-moving

The first question isn't "what's the news". It's "is this even about this company?"

## The tool

```bash
python3 "${CLAUDE_SKILL_DIR}/../morning-scan/trader.py" news NVDA
```

It's the `/morning-scan` tool. If `${CLAUDE_SKILL_DIR}` isn't filled in, it's
`~/.claude/skills/morning-scan/trader.py`. On Windows, type `python` instead of `python3`.

`MOVE` says how big the move was against a normal day. `SAME DAY` has the market and the sector. `SO` puts them
together.

## 1. If it's the whole group

Say that first. If the market dropped 2% and the stock dropped 2.3%, there's no story about the company, and
inventing one is the most common mistake in financial news. Find what moved the group and explain that instead.

## 2. If it's the stock

The feed is mixed: a lot of `HEADLINE` lines are opinion pieces or about other companies. Skip those. Search the web
for what happened, and open the source, best first:

1. the company's own press release or investor page;
2. the official filing, on sec.gov;
3. a news story with named sources.

Check the time. The news has to come **before** the move to be the reason for it.

## 3. Tell them

- What happened, in one or two sentences, with the link and the time.
- How sure you are: "the company announced it at 7am and it opened down 8%" is solid. "Stories are guessing it's
  about" is a guess, so say so.
- If you can't find a reason, say "I couldn't find one". Big moves with no news happen.
- Anything coming up that could move it again: earnings, a court date, a product event, with the date and link.

## The rules

- Never place, change or cancel a real trade, and never open, log in to or connect a brokerage. If they ask
  for that, say this pack doesn't do it, and they place their own trades.
- Never promise or suggest a profit, and never say a stock will go up or down. Show what the numbers say.
- Never tell them what they personally should buy, sell or hold, or how much of their money to use. Show the
  research, say what would prove the idea wrong, and leave the decision to them.
- Every price, date and filing comes from the tool or a page you opened today, with the link. Never from memory.
- End with one line: it's research, not financial advice.
