import datetime as dt
import os
import tempfile
import unittest

import tracker


class TestTracker(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        os.environ["PORTFOLIO_DATA"] = self.folder.name

    def tearDown(self):
        del os.environ["PORTFOLIO_DATA"]
        self.folder.cleanup()

    def operation(self, **fields):
        base = dict(asset_class="Investments", type="Buy", account="Brokerage", institution="Broker",
                    asset="ETF", date="2027-01-05", amount="100", units="2", fees="")
        tracker.add_operation({**base, **fields})

    def position(self):
        return tracker.state()["positions"][0]

    def test_numbers_in_both_notations(self):
        self.assertEqual(tracker.parse_number("€1,234.56"), 1234.56)
        self.assertEqual(tracker.parse_number("1 234,56 €"), 1234.56)
        self.assertEqual(tracker.parse_number("1.234,56"), 1234.56)
        self.assertEqual(tracker.parse_number("12,000"), 12000)
        self.assertEqual(tracker.parse_number("0,085"), 0.085)
        self.assertEqual(tracker.parse_number("0.0165"), 0.0165)
        self.assertIsNone(tracker.parse_number(" "))
        for wrong in ("abc", "nan", "inf"):
            with self.assertRaises(ValueError):
                tracker.parse_number(wrong)

    def test_buy_sell_and_price(self):
        self.operation(amount="101", fees="1")
        self.assertEqual(self.position()["value"], 100)
        tracker.update_prices({"ETF": "60"}, "2027-02-01")
        self.operation(type="Sell", amount="60", units="1")
        p = self.position()
        self.assertEqual((p["units"], p["invested"], p["value"]), (1, 41, 60))
        self.assertEqual(p["price_date"], "2027-02-01")

    def test_savings_with_interest_and_withdrawal(self):
        common = dict(asset_class="Savings", account="Savings account", institution="Bank", asset="", units="")
        for kind, amount in (("Deposit", "1000"), ("Interest", "20"), ("Withdrawal", "200")):
            self.operation(type=kind, amount=amount, **common)
        p = self.position()
        self.assertEqual((p["value"], p["invested"]), (820, 800))

    def test_refused_operations_write_nothing(self):
        for wrong in (dict(amount="-5"), dict(units=""), dict(asset=" "), dict(date="05/01/2027"),
                      dict(type="Withdrawal"), dict(account="")):
            with self.assertRaises(ValueError):
                self.operation(**wrong)
        self.assertEqual(tracker.load("operations"), [])
        self.assertEqual(tracker.load("assets"), [])

    def test_deletion(self):
        self.operation()
        self.operation(amount="50", units="1")
        tracker.delete_operation(1)
        self.assertEqual([o["amount"] for o in tracker.load("operations")], [50])
        with self.assertRaises(ValueError):
            tracker.delete_operation(99)

    def test_holdings(self):
        tracker.save_holding(dict(name="Current account", account="Current account", value="500"))
        tracker.save_holding(dict(name="Crowdfunding", value="100", invested="90"))
        tracker.save_holding(dict(name="Current account", value="700"))
        total = tracker.state()["totals"]["Other"]
        self.assertEqual((total["value"], total["invested"]), (800, 790))
        tracker.snapshot("2027-01-31")
        photo = next(h for h in tracker.load("history") if h["asset_class"] == "Other")
        self.assertEqual(photo["value"], 100)

    def test_holding_keeps_date_and_nature(self):
        tracker.save_holding(dict(name="Bond", value="100", nature="Bonds", purchase_date="2027-01-02"))
        tracker.save_holding(dict(name="Bond", value="110"))
        h = tracker.load("holdings")[0]
        self.assertEqual((h["nature"], h["purchase_date"], h["invested"]), ("Bonds", "2027-01-02", 100))

    def test_automatic_prices(self):
        day = dt.date(2027, 1, 10)
        for name in ("USD", "Old", "Suspect", "Down", "Fund"):
            self.operation(asset=name, code="" if name == "Fund" else f"LON:{name}")
        answers = {
            "USD.L": (55, "USD", day), "EURUSD=X": (1.1, "USD", day),
            "Old.L": (50, "EUR", dt.date(2024, 1, 26)), "Suspect.L": (500, "EUR", day),
        }

        def source(symbol):
            if symbol not in answers:
                raise OSError("offline")
            return answers[symbol]

        result = tracker.refresh_prices(source, day)["refresh"]
        prices = {a["asset"]: a["price"] for a in tracker.load("assets")}
        self.assertEqual(prices, {"USD": 50, "Old": 50, "Suspect": 50, "Down": 50, "Fund": 50})
        self.assertEqual(result["updated"], 1)
        self.assertEqual(set(result["refused"]), {"Old", "Suspect", "Down"})
        self.assertEqual(tracker.load("assets")[0]["price_date"], "2027-01-10")

    def test_ticker_edited_from_the_page(self):
        self.operation()
        tracker.update_prices({}, "2027-01-06", {"ETF": " AIR.PA "})
        self.assertEqual(tracker.load("assets")[0]["ticker"], "AIR.PA")

    def test_rebuild_history(self):
        with self.assertRaises(ValueError):
            tracker.rebuild_history(today=dt.date(2027, 2, 1))
        self.operation(ticker="NONE")

        def offline(symbol):
            raise OSError("offline")

        tracker.update_prices({"ETF": "70"}, "2027-01-19")
        tracker.rebuild_history(offline, dt.date(2027, 1, 19))
        values = {h["date"]: h["value"] for h in tracker.load("history") if h["asset_class"] == "Investments"}
        # Bought at 50 on the 5th, worth 70 two weeks later: halfway in between.
        self.assertEqual(values, {"2027-01-05": 100, "2027-01-12": 120, "2027-01-19": 140})

    def test_one_snapshot_per_day(self):
        self.operation()
        tracker.snapshot("2027-01-31")
        tracker.snapshot("2027-01-31")
        self.assertEqual(len(tracker.load("history")), len(tracker.CLASSES))


if __name__ == "__main__":
    unittest.main()
