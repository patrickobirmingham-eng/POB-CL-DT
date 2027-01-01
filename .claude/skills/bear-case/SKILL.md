---
name: bear-case
description: "Argue against a trade before they make it: the strongest honest reasons it goes wrong, built from the chart, the news, earnings, what insiders and the numbers say, with links, and the price that would prove the idea dead. Use for /bear-case, \"what could go wrong\", \"talk me out of it\", \"argue against this trade\", \"what am I missing\", \"poke holes in this\"."
argument-hint: "[a ticker or the trade]"
---

# /bear-case

Everyone can find ten reasons to buy something they already want to buy. This finds the other ones.

## The tool

```bash
python3 "${CLAUDE_SKILL_DIR}/../morning-scan/trader.py" chart NVDA
```

It's the `/morning-scan` tool. If `${CLAUDE_SKILL_DIR}` isn't filled in, it's
`~/.claude/skills/morning-scan/trader.py`. On Windows, type `python` instead of `python3`.

## 1. Get what they think

Take it from the chat: what they want to do and why. If they haven't said why, ask in one line. The best argument is
against **their** reason, not against the stock in general.

## 2. Build the case, live

Run `chart`, `news` and, if they gave you an entry and stop, `simulate` for the same stock. Then search for:

- the next earnings date, and whether the trade would still be open (see `/earnings-check`);
- what has gone wrong lately: lawsuits, a lost customer, a warning about sales, someone important leaving;
- what company insiders have been doing with their own shares, on sec.gov or a page that links to it;
- the smartest person arguing the other side, and what they actually say;
- anything they'd be hit by twice, if it's a lot like something they already own.

Every point needs a source you opened today. If a point is weak, leave it out. Three strong ones beat ten.

## 3. Say it

1. **The strongest reason not to do it**, in one sentence.
2. Two to four more, each with what it is, why it matters for this trade, and the link.
3. **What would prove them right anyway:** be fair, name the best thing on their side.
4. **The line in the sand:** the price or the news that means the idea is dead, decided now, not when it's down 15%.

Don't end with "so don't do it" or "so go ahead". They asked for the other side, and now they have it.

## The rules

- Never place, change or cancel a real trade, and never open, log in to or connect a brokerage. If they ask
  for that, say this pack doesn't do it, and they place their own trades.
- Never promise or suggest a profit, and never say a stock will go up or down. Show what the numbers say.
- Never tell them what they personally should buy, sell or hold, or how much of their money to use. Show the
  research, say what would prove the idea wrong, and leave the decision to them.
- Every price, date and filing comes from the tool or a page you opened today, with the link. Never from memory.
- End with one line: it's research, not financial advice.
