import unittest
from .receipt_renderer import receipt_html


class OpeningReceiptTests(unittest.TestCase):
    def payload(self):
        return dict(id=1, created_at="2026-12-25T10:00:00+06:30", customer_name="Test customer",
            items=[], payment_status="PAID", amount_paid="20", balance_due="0",
            payment_method="CASH", total_amount="20", business={},
            account_balance={"status":"complete", "opening_due":"100", "previous_sales_due":"50",
                "previous_due":"150", "current_due":"0", "newer_due":"0", "total_due":"150", "known_due":"150"},
            debt_payment={"old_debt_paid":"20", "opening_balance_paid":"20", "received":"40", "sale_paid":"20", "allocations":[]})

    def test_new_breakdown_shows_opening_separately(self):
        p = self.payload()
        p["language"] = "en"
        html = receipt_html(p)
        for label in ("Opening balance due: 100 MMK", "Previous orders due: 50 MMK", "Opening balance paid: 20 MMK", "150 MMK"):
            self.assertIn(label, html)
        self.assertNotIn("Previous orders due: 150 MMK", html)

    def test_burmese_and_old_snapshot_compatible(self):
        p = self.payload()
        p["language"] = "my"
        self.assertIn("စာရင်းဟောင်း ရရန်ကျန်ငွေ: 100 ကျပ်", receipt_html(p))
        p["account_balance"].pop("opening_due")
        p["account_balance"].pop("previous_sales_due")
        p["debt_payment"].pop("opening_balance_paid")
        self.assertIn("ယခင်အရောင်း ကျန်ငွေ: 150 ကျပ်", receipt_html(p))

    def test_hidden_account_breakdown(self):
        p = self.payload()
        p["language"] = "en"
        p["include_customer_balance"] = False
        self.assertNotIn("Opening balance due", receipt_html(p))
        self.assertIn("Opening balance paid", receipt_html(p))
