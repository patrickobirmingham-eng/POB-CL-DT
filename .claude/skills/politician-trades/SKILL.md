---
name: politician-trades
description: "Show every stock U.S. politicians just reported buying (or selling), read straight from the official House filings, with who, how much, when they traded, when they reported it, and what the price did since. Can add the Senate too. Use for /politician-trades, \"what are politicians buying\", \"congress trades\", \"what did Pelosi buy\", \"politician stock trades\", \"stocks congress is buying\", \"who in congress bought NVDA\"."
argument-hint: "[nothing, a name, or a ticker]"
---

# /politician-trades

Members of Congress have to report their stock trades. This reads the reports themselves, not a website about them.

## The tool

```bash
python3 "${CLAUDE_SKILL_DIR}/../morning-scan/trader.py" politicians --days 30 --out .
```

It's the `/morning-scan` tool. If `${CLAUDE_SKILL_DIR}` isn't filled in, it's
`~/.claude/skills/morning-scan/trader.py`. On Windows, type `python` instead of `python3`.

- `--days 7` for just this week, up to `--days 365`.
- `--member Pelosi` for one person. `--ticker NVDA` for one stock.
- `--sells` for what they sold.
- `--late` includes trades that were more than 90 days old when they were reported.
- `--add trades.csv` adds trades you read off a report yourself.
- `--top 25` is how many get the details in the chat. The page always has every stock.

The first run reads each filing, so it can take a minute. After that it remembers them.

## 1. Run it

`FOUND` has the totals. Stocks are in order of how many different politicians bought them, then by how much. Each
line has who, their seat, whose account it was (`self`, `spouse`, `joint`, `child`), the range, the day they
traded and the day they reported it.

- `ALSO SOLD`: the same person sold it in the same days. Always say so, because the buy on its own is misleading.
- `OLD NEWS`: trades reported years or months late. They're left out of the ranking, because they aren't recent.
- `LOCKED`: the House saved these so tools can't copy from them, but anyone can open and read them. That's every report
  filed online up to September 22, 2026, so you'll see it when they ask about a person or go back a few months.
  Read them yourself, like the next section says.
- `ON PAPER`: scans of paper forms. The tool can't read those. Open the link and read it yourself if they ask
  about that person.
- `MISSING`: run it again.

### Reading a locked report

The tool already saved the PDF, and its path is on the `LOCKED` line. Open it with your Read tool, every page, and put
the trades in a CSV with these headings. Then run the same command again with `--add trades.csv`:

```
filed,who,date,ticker,name,type,amount,owner,kind,about,url
2026-08-21,Jane Example,2026-07-24,NVDA,NVIDIA Corporation,Purchase,"$1,001 - $15,000",spouse,OP,"50 call options, $150 strike, expires 6/17/27",https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/2026/20000000.pdf
```

- One row for every line in the report, exactly as it has it. If you can't make something out, say so. Never guess.
- `type` is Purchase for P, Sale for S and Exchange for E. `kind` is the two letters in brackets after the name, like ST
  or OP. Leave `ticker` empty if there isn't one.
- `owner` is spouse for SP, joint for JT, child for DC, and self when that column is empty.
- `about` is the report's own description, kept short. For options, always say put or call, the strike and the date, because
  a put is a bet that it falls. Keep it when shares came from using options they already had, or were given away and not sold.
- `url` is the link from the `LOCKED` line. That's how the tool knows which report it is.

Each report only needs this once, because the tool remembers it. If they asked about one person, read that person's. If it's
a long list, don't read them all. Say how many are locked, and ask who they care about. Don't try to unlock the file, and if
you can't open one, leave it and say so.

## 2. The Senate

The House comes in automatically. The Senate's site doesn't let tools in, so don't try to get around it. Offer
the choice:

- **With their browser (about two minutes).** If Claude in Chrome is connected, open
  https://efdsearch.senate.gov/search/ in it. The site shows an agreement first: **they** read it and tick it, not
  you. Then pick **Periodic Transactions**, filed in the last 30 days, and open the electronic reports. Copy each
  stock trade into a CSV with these headings, then run the same command with `--add senate.csv`:

  ```
  filed,senator,date,ticker,name,type,amount,owner,url
  2026-12-15,Jane Example,2026-12-01,NVDA,NVIDIA,Purchase,"$1,001 - $15,000",self,https://...
  ```

- **Without it.** Search the news for recent Senate stock disclosures and list what you find separately, with
  links, as "reported in the news", never mixed into the list from the filings.

If they skip it, say the list is the House only.

## 3. Show them

1. The headline: "In the last 30 days, 16 politicians reported buying 134 stocks." Use the real numbers from `FOUND`.
2. The top ten as a table: stock, who, the range, when they traded, when they reported it, and the price since the first
   buy.
3. Anything unusual: several people buying the same thing, options, or a much bigger amount than the rest. An option
   isn't the same as buying the stock: a put is a bet that it falls. The line shows the strike and the date when the
   filing gives them. If it doesn't, open the filing before you say what it was.
4. The page, opened or its path. It has every single stock, and every name on it links to the real filing. If they asked
   for every single one, list the rest of the tickers in the chat too, from `THE REST`.
5. How many reports are still `LOCKED` or `ON PAPER`, if there are any, because those buys are missing from the list.
6. The two things that keep it honest: they have up to 45 days to report, so this is what they **reported**, not
   what they're doing today, and it's a range, not an exact amount.

If you talk about a named person, stick to what the filing says. A trade in a spouse's account is a spouse's
trade. Never say or hint that anyone broke the law or traded on secret information. Past the 45 days, say "reported
late" and nothing more.

By law these filings can't be used for commercial purposes, other than by the news media. Looking at them for
themselves is fine, so only bring it up if they want to use the list in a business.

## The rules

- Never place, change or cancel a real trade, and never open, log in to or connect a brokerage. If they ask
  for that, say this pack doesn't do it, and they place their own trades.
- Never promise or suggest a profit, and never say a stock will go up or down. Show what the numbers say.
- Never tell them what they personally should buy, sell or hold, or how much of their money to use. Show the
  research, say what would prove the idea wrong, and leave the decision to them.
- Every price, date and filing comes from the tool or a page you opened today, with the link. Never from memory.
- End with one line: it's research, not financial advice.
