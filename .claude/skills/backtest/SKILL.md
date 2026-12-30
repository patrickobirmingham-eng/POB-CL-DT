---
name: backtest
description: "Find out if a trading setup actually works, on up to nine years of real prices: how many trades, how many won, the average, the worst drop, whether it stopped working, whether it could just be luck, and whether buying and holding would have beaten it. Use for /backtest, \"does this strategy work\", \"backtest this\", \"test this setup\", \"do breakouts work on NVDA\", \"would this have made money\"."
argument-hint: "[a ticker or a few, and a setup]"
---

# /backtest

Most setups people swear by don't survive this. Better to find out here.

## The tool

```bash
python3 "${CLAUDE_SKILL_DIR}/../morning-scan/trader.py" backtest NVDA --setup breakout --years 5
```

It's the `/morning-scan` tool. If `${CLAUDE_SKILL_DIR}` isn't filled in, it's
`~/.claude/skills/morning-scan/trader.py`. On Windows, type `python` instead of `python3`.

- One stock, or up to 60 with commas: `AAPL,MSFT,KO,JPM`. More stocks means more trades, and more trades means a
  more honest answer.
- `--setup` is one the scan uses: `breakout`, `pullback`, `surge` (a big up day on heavy volume), `bounce` (oversold
  and turning up), or `all`.
- `--years` up to 9, `--hold` up to how many days to stay in.

These are trades held for days, on daily prices. It doesn't test trades that are over by the close.

## If they have their own rules

Get them exact first: what has to happen to buy, where the stop goes, when they sell. If it matches one of the four,
use that. If it doesn't, write a short Python script that imports the tool (`bars`, `Study`, `sma`, `rsi` and `atr`
are all there), and follow the same honesty: decide using only what was known that day, buy the next day, count the
stop first if both were hit, and take off costs.

## Show them

1. How many trades, how many won, and the average.
2. **`JUST HOLDING`.** If doing nothing won, that's the headline.
3. `FIRST HALF` and `SECOND HALF`. If it worked and then stopped, say so.
4. `LUCK OR NOT`, in those words.
5. `WORST DROP`, if it's one stock.
6. What was tested, in plain words, from `THE SETUP` and `THEN`.

Under 30 trades means nothing. For one stock, go to `--years 9` first. If it's still too few, say "that's too few to
know" and add five to ten big companies in the same business. Never keep changing the settings
until something looks good and present that as the answer. If they want to try variations, tell them how many you
tried.

## The rules

- Never place, change or cancel a real trade, and never open, log in to or connect a brokerage. If they ask
  for that, say this pack doesn't do it, and they place their own trades.
- Never promise or suggest a profit, and never say a stock will go up or down. Show what the numbers say.
- Never tell them what they personally should buy, sell or hold, or how much of their money to use. Show the
  research, say what would prove the idea wrong, and leave the decision to them.
- Every price, date and filing comes from the tool or a page you opened today, with the link. Never from memory.
- End with one line: it's research, not financial advice.
