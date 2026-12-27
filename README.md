# Investment Tracker

A **local** dashboard to follow savings accounts, ISAs, brokerage accounts, life
insurance, pensions and crowdfunding, asset by asset.

No connection to your banks, no account to create, nothing to install but Python.
Your data stays in CSV files on your machine. Amounts are in euros.

## Start

You need Python 3.9 or later and a recent browser (Chrome 117, Firefox 119,
Safari 17.4 or later).

```bash
git clone https://github.com/AmauryFaure/investment-tracker.git
```

```bash
cd investment-tracker
```

To have a look with made-up data (a throwaway copy, nothing is kept):

```bash
python3 tracker.py --demo
```

The demo opens on <http://127.0.0.1:8770>, without disturbing a tracker already running.

To start with your own:

```bash
python3 tracker.py
```

The page opens on <http://127.0.0.1:8765>. Ctrl+C stops the server.
On macOS, double-clicking `Portfolio.command` does the same.

Everything else happens in the page.

## What you get

- **Overview**: net worth, how it evolved, how it is split.
- **By asset**: one fund summed across several accounts, with its fees.
- **By account**: totals per account and per kind of investment.
- **Operations**: buys, sells, deposits, withdrawals, interest, with filters.
- **Update**: prices and tickers, current account and other holdings.

## Entering your investments

1. **Savings accounts**: *Operations* → *New account…* → class “Savings”. Start with
   a deposit equal to the current balance.
2. **Securities**: class “Investments”, one operation per buy or sell. *Amount* is
   what was debited, fees included; *Of which fees* isolates the fees.
3. **The rest** (current account, crowdfunding, objects): *Update* → *Current account
   and other holdings*. The types “Current account” and “Cash” count in the total but
   not in the curve.

## Automatic prices

Give a **Yahoo Finance ticker** to an asset, when you create it or later in *Update*
(`AIR.PA` for a share listed in Paris; for a fund, search its ISIN on Yahoo Finance,
the ticker often looks like `0P….F`).

When the page opens, those tickers (only them, never your amounts) are sent to Yahoo
Finance, a free and unofficial source. USD and GBP prices are converted to euros. A
price older than 10 days, or more than 30% away from the previous one, is refused and
reported. Without a ticker, the asset stays manual and nothing is sent.

## Rebuilding the curve

Every save adds a point at today's date. After entering past operations, press
**Rebuild curve** on the overview: the curve is recomputed week by week, from the
date of your first operation or holding.

Without a price history, values are estimated between the price you paid and the
last known price. The previous curve is kept next to the new one.

## Your data

Everything is in `data/`, ignored by git:

| File | Content |
|---|---|
| `operations.csv` | the log of operations |
| `assets.csv` | category, last price and ticker of each asset |
| `holdings.csv` | current account and other holdings |
| `history.csv` | totals per class and date |

The previous version of each file is kept as `.bak`. The files are **not
encrypted**: lock your session and do not commit them. The `PORTFOLIO_DATA`
variable moves them elsewhere, `PORTFOLIO_PORT` changes the port.

The server only listens on `127.0.0.1` and refuses requests coming from other sites.
It has no password: do not expose it on a network.

## Tests

```bash
python3 -m unittest
```

## Disclaimer

A personal tracking tool, without warranty. It gives no financial or tax advice, and
its figures do not replace your statements.

## License

[MIT](LICENSE)
