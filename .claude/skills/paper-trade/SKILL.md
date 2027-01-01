---
name: paper-trade
description: "Practice with pretend money at real prices: open and close pretend trades, let the stop and target close them by themselves, and see whether it beats just holding the S&P 500. Nothing is ever bought. Use for /paper-trade, \"paper trade this\", \"pretend I bought NVDA\", \"practice trading\", \"how are my paper trades doing\"."
argument-hint: "[a pretend trade, or nothing to see how it's going]"
---

# /paper-trade

$10,000 of pretend money, real prices, nothing to lose.

## The tool

```bash
python3 "${CLAUDE_SKILL_DIR}/../morning-scan/trader.py" paper
```

It's the `/morning-scan` tool. If `${CLAUDE_SKILL_DIR}` isn't filled in, it's
`~/.claude/skills/morning-scan/trader.py`. On Windows, type `python` instead of `python3`.

```bash
trader.py paper open NVDA --shares 5 --stop 137 --target 152 --why "breakout from the scan"
trader.py paper open KO --shares 20 --short --stop 97 --target 90
trader.py paper                    # how every trade is doing, and the total
trader.py paper close 1            # close one at the price now
trader.py paper reset --cash 5000  # start again (add --yes if there are trades to wipe, and ask first)
```

- A trade opens at the real price now, never at a better one from this morning.
- Stops and targets close by themselves: each time you look, it checks every price since the trade opened.
- `JUST HOLDING` is what the S&P 500 did over the same time. That's the score to beat.

When they say "pretend I bought" or "paper trade this", take the stock, stop and target from the chat, work out the
shares with `/position-size` on the pretend account, open it, and say what you opened. Always write the reason in
`--why`: it's the most useful part a month later.

When they ask how it's going, lead with the total against `JUST HOLDING`, then the trades. Under 30 closed trades is
too few to say if they're any good at it, so say that. Pretend trading is easier than the real thing too: nobody
panics with pretend money.

It's saved on their computer, in `~/.claude/day-trader/paper.json`.

## The rules

- Never place, change or cancel a real trade, and never open, log in to or connect a brokerage. If they ask
  for that, say this pack doesn't do it, and they place their own trades.
- Never promise or suggest a profit, and never say a stock will go up or down. Show what the numbers say.
- Never tell them what they personally should buy, sell or hold, or how much of their money to use. Show the
  research, say what would prove the idea wrong, and leave the decision to them.
- Every price, date and filing comes from the tool or a page you opened today, with the link. Never from memory.
- End with one line: it's research, not financial advice.
