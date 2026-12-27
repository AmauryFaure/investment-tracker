#!/usr/bin/env python3
"""Local portfolio tracker, asset by asset. No bank connection.

The only outside call: quotes for listed assets, asked from Yahoo Finance with
the ticker symbol alone.
"""

import bisect
import csv
import datetime as dt
import io
import json
import math
import os
import re
import shutil
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PORT = int(os.environ.get("PORTFOLIO_PORT", "8765"))

CLASSES = ["Savings", "Investments", "Other"]
# Operation types per class; those in OUTFLOWS are stored as negative amounts.
TYPES = {"Savings": ["Deposit", "Withdrawal", "Interest"], "Investments": ["Buy", "Sell", "Referral"]}
OUTFLOWS = {"Withdrawal", "Sell"}

TABLES = {
    "operations": ["id", "date", "asset_class", "account", "institution", "type", "asset", "amount", "fees", "units"],
    "assets": ["asset", "code", "category", "price", "price_date", "ticker"],
    "holdings": ["name", "asset_class", "account", "invested", "fees", "value", "value_date", "nature", "purchase_date"],
    "history": ["date", "asset_class", "invested", "value"],
}
NUMBERS = {"id", "amount", "fees", "units", "price", "invested", "value"}
lock = threading.Lock()

# Money at hand: its value is its purchase price, and it stays out of the history.
CASH = {"Current account", "Cash"}

# "PLACE:CODE" exchange codes (Google Finance style) to Yahoo suffixes.
EXCHANGES = {"EPA": ".PA", "BIT": ".MI", "LON": ".L", "AMS": ".AS", "ETR": ".DE"}
MAX_QUOTE_AGE = 10  # days
MAX_PRICE_MOVE = 0.3


def data_dir():
    path = Path(os.environ.get("PORTFOLIO_DATA", ROOT / "data"))
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def write_atomically(path, text):
    """Atomic write, keeping the previous version as .bak."""
    if path.exists():
        backup = path.with_name(path.name + ".bak")
        backup.write_bytes(path.read_bytes())
        backup.chmod(0o600)
    draft = path.with_name(path.name + ".tmp")
    draft.write_text(text, encoding="utf-8")
    draft.chmod(0o600)
    draft.replace(path)


def load(table):
    path = data_dir() / f"{table}.csv"
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        for field in NUMBERS & row.keys():
            row[field] = float(row[field] or 0)
    return rows


def save(table, rows):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=TABLES[table], lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    write_atomically(data_dir() / f"{table}.csv", buffer.getvalue())


def parse_number(entry):
    """Accepts "€1,234.56", "1 234,56", "1.234,56" or "0.5". Empty gives None."""
    text = re.sub(r"[\s€]", "", str(entry if entry is not None else ""))
    if not text:
        return None
    if "," in text and "." in text:
        # The last separator is the decimal one.
        thousands, decimal = (",", ".") if text.rfind(".") > text.rfind(",") else (".", ",")
        text = text.replace(thousands, "").replace(decimal, ".")
    elif re.fullmatch(r"-?[1-9]\d{0,2}(,\d{3})+", text):
        text = text.replace(",", "")
    else:
        text = text.replace(",", ".")
    try:
        number = float(text)
    except ValueError:
        raise ValueError(f"Unreadable number: {entry}")
    if not math.isfinite(number):
        raise ValueError(f"Unreadable number: {entry}")
    return number


def parse_date(entry):
    try:
        return dt.date.fromisoformat(str(entry)).isoformat()
    except ValueError:
        raise ValueError("Expected a date as YYYY-MM-DD")


def positions(operations, assets):
    """One line per account and asset. Invested = buys minus sells."""
    sheets = {a["asset"]: a for a in assets}
    lines = {}
    for o in operations:
        key = (o["asset_class"], o["account"], o["institution"], o["asset"])
        p = lines.setdefault(key, {"invested": 0.0, "fees": 0.0, "units": 0.0, "balance": 0.0})
        p["balance"] += o["amount"]
        p["invested"] += 0 if o["type"] == "Interest" else o["amount"]
        p["fees"] += o["fees"]
        p["units"] += o["units"]
    result = []
    for (asset_class, account, institution, asset), p in sorted(lines.items()):
        sheet = sheets.get(asset, {})
        listed = asset_class == "Investments"
        if listed:
            value, category = p["units"] * sheet.get("price", 0), sheet.get("category", "")
        else:
            value, category = p["balance"], "Savings"
        result.append(
            {
                "asset_class": asset_class,
                "account": account,
                "institution": institution,
                "asset": asset,
                "category": category or "Unclassified",
                "units": round(p["units"], 4) if listed else None,
                "price": sheet.get("price") if listed else None,
                "price_date": sheet.get("price_date", ""),
                "invested": round(p["invested"], 2),
                "fees": round(p["fees"], 2),
                "value": round(value, 2),
            }
        )
    return result


def totals(position_lines, holdings):
    result = {c: {"invested": 0.0, "fees": 0.0, "value": 0.0} for c in CLASSES}
    for line in [*position_lines, *holdings]:
        for field in ("invested", "fees", "value"):
            result[line["asset_class"]][field] += line[field]
    return {c: {k: round(v, 2) for k, v in t.items()} for c, t in result.items()}


def investments_only(holdings):
    return [h for h in holdings if h["account"] not in CASH]


def snapshot(day=None):
    """Adds today's totals to the history. One snapshot per day.

    Cash is left out: it moves with everyday spending and would blur the curve of
    invested savings.
    """
    day = day or dt.date.today().isoformat()
    current = totals(positions(load("operations"), load("assets")), investments_only(load("holdings")))
    kept = [h for h in load("history") if h["date"] != day]
    kept += [{"date": day, "asset_class": c, "invested": t["invested"], "value": t["value"]} for c, t in current.items()]
    save("history", sorted(kept, key=lambda h: (h["date"], h["asset_class"])))


def add_operation(d):
    asset_class, kind = d.get("asset_class"), d.get("type")
    if kind not in TYPES.get(asset_class, []):
        raise ValueError("Unknown operation type")
    account = str(d.get("account", "")).strip()
    institution = str(d.get("institution", "")).strip()
    if not account:
        raise ValueError("Enter the account (ISA, brokerage, savings account…)")
    amount = parse_number(d.get("amount"))
    if amount is None or amount <= 0:
        raise ValueError("Enter a positive amount, the type gives the direction")
    fees = parse_number(d.get("fees")) or 0.0
    asset, units = "", 0.0
    if asset_class == "Investments":
        asset = str(d.get("asset", "")).strip()
        units = parse_number(d.get("units"))
        if not asset or units is None or units <= 0:
            raise ValueError("Enter the asset and the number of units")
    sign = -1 if kind in OUTFLOWS else 1
    operations = load("operations")
    operation = {
        "id": int(max((o["id"] for o in operations), default=0)) + 1,
        "date": parse_date(d.get("date")),
        "asset_class": asset_class,
        "account": account,
        "institution": institution,
        "type": kind,
        "asset": asset,
        "amount": sign * amount,
        "fees": fees,
        "units": sign * units,
    }
    assets = load("assets")
    if asset and asset not in {a["asset"] for a in assets}:
        # New asset: the purchase price stands as its price until it is updated.
        assets.append(
            {
                "asset": asset,
                "code": str(d.get("code", "")).strip(),
                "ticker": str(d.get("ticker", "")).strip(),
                "category": str(d.get("category", "")).strip() or "Unclassified",
                "price": round((amount - fees) / units, 4),
                "price_date": operation["date"],
            }
        )
        save("assets", assets)
    save("operations", operations + [operation])


def delete_operation(identifier):
    operations = load("operations")
    kept = [o for o in operations if int(o["id"]) != int(identifier)]
    if len(kept) == len(operations):
        raise ValueError("Operation not found")
    save("operations", kept)


def update_prices(prices, day, tickers=None):
    """Only touches prices that actually change, to keep their date honest."""
    day = parse_date(day)
    assets = load("assets")
    sheets = {a["asset"]: a for a in assets}
    for name, entry in prices.items():
        price = parse_number(entry)
        if name not in sheets:
            raise ValueError(f"Unknown asset: {name}")
        if price is None or price < 0:
            raise ValueError(f"Missing or negative price: {name}")
        sheets[name].update(price=price, price_date=day)
    for name, ticker in (tickers or {}).items():
        if name not in sheets:
            raise ValueError(f"Unknown asset: {name}")
        sheets[name]["ticker"] = str(ticker).strip()
    save("assets", assets)


def ticker_of(asset):
    """The "ticker" column of assets.csv wins over the exchange code."""
    if asset.get("ticker"):
        return asset["ticker"]
    place, _, code = asset.get("code", "").partition(":")
    return code + EXCHANGES[place] if code and place in EXCHANGES else ""


def fetch_quote(symbol):
    """Last known quote: (price, currency, date)."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range=5d&interval=1d"
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=10) as response:
        meta = json.load(response)["chart"]["result"][0]["meta"]
    return meta["regularMarketPrice"], meta["currency"], dt.date.fromtimestamp(meta["regularMarketTime"])


def quote_in_euros(symbol, source, today):
    price, currency, day = source(symbol)
    if (today - day).days > MAX_QUOTE_AGE:
        raise ValueError(f"no quote since {day.isoformat()}")
    if currency == "GBp":
        price, currency = price / 100, "GBP"
    if currency != "EUR":
        if currency not in ("USD", "GBP"):
            raise ValueError(f"unsupported currency: {currency}")
        price /= source(f"EUR{currency}=X")[0]
    return round(price, 4), day.isoformat()


def find_quotes(assets, held, source=fetch_quote, today=None):
    """Looks up the listed assets you hold. Returns quotes and reasoned refusals."""
    today = today or dt.date.today()
    quotes, refused = {}, {}
    for asset in assets:
        name, symbol = asset["asset"], ticker_of(asset)
        if name not in held or not symbol:
            continue
        try:
            price, day = quote_in_euros(symbol, source, today)
            previous = asset["price"]
            if price <= 0 or (previous and abs(price / previous - 1) > MAX_PRICE_MOVE):
                raise ValueError(f"suspicious price (€{price} against €{previous})")
            quotes[name] = (price, day)
        except ValueError as error:
            refused[name] = str(error)
        except (OSError, KeyError, TypeError, IndexError, ZeroDivisionError):
            refused[name] = "source unreachable or unreadable answer"
    return quotes, refused


def refresh_prices(source=fetch_quote, today=None):
    with lock:
        assets = load("assets")
        held = {p["asset"] for p in positions(load("operations"), assets) if p["units"]}
    quotes, refused = find_quotes(assets, held, source, today)  # network outside the lock
    with lock:
        assets = load("assets")
        changed = False
        for a in assets:
            if a["asset"] in quotes and (a["price"], a["price_date"]) != quotes[a["asset"]]:
                a["price"], a["price_date"] = quotes[a["asset"]]
                changed = True
        if changed:
            save("assets", assets)
            snapshot()
        return {**state(), "refresh": {"updated": len(quotes), "refused": refused}}


def save_holding(d):
    """Current account, crowdfunding, objects: a value entered by hand."""
    name = str(d.get("name", "")).strip()
    value = parse_number(d.get("value"))
    if not name or value is None:
        raise ValueError("Enter a name and a value")
    holdings = load("holdings")
    previous = next((h for h in holdings if h["name"] == name), None)
    account = str(d.get("account") or (previous or {}).get("account") or "Other").strip()
    invested = parse_number(d.get("invested"))
    if account in CASH:
        invested = value
    elif invested is None:
        invested = previous["invested"] if previous else value
    bought = str(d.get("purchase_date") or "").strip()
    holding = {
        "name": name,
        "asset_class": "Other",
        "account": account,
        "invested": invested,
        "fees": previous["fees"] if previous else 0.0,
        "value": value,
        "value_date": dt.date.today().isoformat(),
        "nature": str(d.get("nature") or (previous or {}).get("nature") or "").strip(),
        "purchase_date": parse_date(bought) if bought else (previous or {}).get("purchase_date") or "",
    }
    save("holdings", [h for h in holdings if h["name"] != name] + [holding])


def price_series(symbol, convert=True):
    """Two years of closing prices in euros: {ISO date: price}."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range=2y&interval=1d"
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=15) as response:
        data = json.load(response)["chart"]["result"][0]
    currency = data["meta"]["currency"]
    prices = {
        dt.date.fromtimestamp(t).isoformat(): c
        for t, c in zip(data.get("timestamp", []), data["indicators"]["quote"][0].get("close", []))
        if c
    }
    if currency == "GBp":
        prices, currency = {d: c / 100 for d, c in prices.items()}, "GBP"
    if convert and currency != "EUR":
        rates = price_series(f"EUR{currency}=X", convert=False)
        prices = {d: c / last_known(rates, d) for d, c in prices.items()}
    return prices


def last_known(prices, day):
    """Last price known at that date (the first one if the series starts later)."""
    dates = sorted(prices)
    return prices[dates[max(bisect.bisect_right(dates, day) - 1, 0)]]


def interpolate(points, day):
    dates = sorted(points)
    i = bisect.bisect_right(dates, day)
    if i == 0 or i == len(dates):
        return points[dates[max(i - 1, 0)]]
    a, b = (dt.date.fromisoformat(dates[k]) for k in (i - 1, i))
    share = (dt.date.fromisoformat(day) - a) / (b - a)
    return points[dates[i - 1]] + share * (points[dates[i]] - points[dates[i - 1]])


def past_prices(assets, operations, today, source):
    result = {}
    for sheet in assets:
        name, symbol = sheet["asset"], ticker_of(sheet)
        buys = {
            o["date"]: (o["amount"] - o["fees"]) / o["units"]
            for o in operations
            if o["asset"] == name and o["type"] == "Buy" and o["units"] > 0 and o["amount"] > 0
        }
        prices = {}
        if symbol:
            try:
                prices = source(symbol)
            except (OSError, KeyError, TypeError, IndexError, ValueError):
                pass  # fall back to the prices you paid
        # A series that is too short says nothing about the past.
        if len(prices) > 20:
            result[name] = (prices, last_known)
        else:
            result[name] = ({**buys, today: sheet["price"]}, interpolate)
    return result


def rebuild_history(source=price_series, today=None):
    """Recomputes the history week by week from the real dates.

    Past prices come from Yahoo (only ticker symbols are sent); without them they
    are interpolated between the prices you paid and the last known price.
    """
    today = today or dt.date.today()
    with lock:
        assets, operations = load("assets"), load("operations")
    prices = past_prices(assets, operations, today.isoformat(), source)  # network outside the lock
    with lock:
        operations, assets, holdings = load("operations"), load("assets"), load("holdings")
        owned_since = [h.get("purchase_date") or h["value_date"] for h in investments_only(holdings)]
        dates = [o["date"] for o in operations] + owned_since
        if not dates:
            raise ValueError("Nothing to rebuild yet: add an operation first")
        history, day = [], dt.date.fromisoformat(min(dates))
        while day < today:
            date = day.isoformat()
            lines = positions([o for o in operations if o["date"] <= date], assets)
            for p in lines:
                if p["asset_class"] == "Investments" and p["asset"] in prices:
                    known, read = prices[p["asset"]]
                    p["value"] = p["units"] * read(known, date) if p["units"] else 0.0
            owned = [h for h in investments_only(holdings) if (h.get("purchase_date") or h["value_date"]) <= date]
            for asset_class, total in totals(lines, owned).items():
                history.append({"date": date, "asset_class": asset_class, "invested": total["invested"], "value": total["value"]})
            day += dt.timedelta(days=7)
        path = data_dir() / "history.csv"
        if path.exists():
            shutil.copy(path, path.with_name("history.before-rebuild.csv"))
        save("history", history)
        snapshot(today.isoformat())
        return state()


def state():
    operations, assets, holdings = load("operations"), load("assets"), load("holdings")
    lines = positions(operations, assets)
    return {
        "types": TYPES,
        "positions": lines,
        "totals": totals(lines, holdings),
        "operations": sorted(operations, key=lambda o: (o["date"], o["id"]), reverse=True),
        "assets": assets,
        "holdings": holdings,
        "history": load("history"),
    }


ACTIONS = {
    "/api/operation": add_operation,
    "/api/delete": lambda d: delete_operation(d["id"]),
    "/api/prices": lambda d: update_prices(d["prices"], d["date"], d.get("tickers")),
    "/api/holding": save_holding,
}


class Handler(BaseHTTPRequestHandler):
    def allowed(self):
        """Refuses any call that does not come from the local page itself."""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (origin is None or origin in {f"http://{h}" for h in hosts})

    def reply(self, code, content, mime="application/json"):
        body = content if isinstance(content, bytes) else json.dumps(content).encode()
        self.send_response(code)
        self.send_header("Content-Type", f"{mime}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.allowed():
            return self.reply(403, {"error": "Forbidden"})
        if self.path == "/":
            return self.reply(200, (ROOT / "page.html").read_bytes(), "text/html")
        if self.path == "/api/state":
            with lock:
                return self.reply(200, state())
        self.reply(404, {"error": "Not found"})

    def do_POST(self):
        if not self.allowed() or self.headers.get("Content-Type") != "application/json":
            return self.reply(403, {"error": "Forbidden"})
        if self.path == "/api/refresh":
            return self.reply(200, refresh_prices())
        if self.path == "/api/rebuild":
            try:
                return self.reply(200, rebuild_history())
            except ValueError as error:
                return self.reply(400, {"error": str(error)})
        action = ACTIONS.get(self.path)
        if not action:
            return self.reply(404, {"error": "Not found"})
        try:
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            with lock:
                action(payload)
                snapshot()
                self.reply(200, state())
        except (ValueError, KeyError, TypeError) as error:
            self.reply(400, {"error": str(error)})

    def log_message(self, *args):
        pass


def main():
    port = PORT
    if "--demo" in sys.argv:
        # A port of its own: the demo runs next to your tracker.
        port = int(os.environ.get("PORTFOLIO_PORT", "8770"))
        # A throwaway copy: the demo never touches your data.
        copy = tempfile.mkdtemp(prefix="portfolio-demo-")
        shutil.copytree(ROOT / "example", copy, dirs_exist_ok=True)
        os.environ["PORTFOLIO_DATA"] = copy
    url = f"http://127.0.0.1:{port}/"
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        sys.exit(f"Port {port} is already in use. The tracker may already be running: {url}")
    print(f"Portfolio tracker: {url}\nCtrl+C to stop.", flush=True)
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
