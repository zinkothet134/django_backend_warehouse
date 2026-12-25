"""Integration tests. Must run only against a disposable local Django test database."""
from decimal import Decimal as D
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models.deletion import ProtectedError
from django.test import TransactionTestCase, override_settings, Client as WebClient
from django.utils import timezone
from django_tenants.utils import tenant_context
from customers.models import Client, Domain
from .models import Customer, Order, OrderPayment, OpeningBalanceEntry
from .opening_balance import admin_change, opening_due, with_customer_balances
from .debt_checkout import validated_plan, settle_old_debts, receipt_debt_payment
from .customer_balance import customer_balance
from .returns_analytics import extended_financials
from .serializers import CustomerSerializer

@override_settings(ALLOWED_HOSTS=["opening-a.test", "opening-b.test"])
class OpeningBalanceTests(TransactionTestCase):
    def setUp(self):
        cfg = connection.settings_dict
        if cfg.get("HOST") not in ("127.0.0.1", "localhost", "::1", "") or cfg.get("NAME") != "test_footwear_pos_dev":
            self.fail("Safety stop: use disposable local test_footwear_pos_dev only.")
        connection.set_schema_to_public()
        self.tenants = []
        for schema, host in (("opening_a_test", "opening-a.test"), ("opening_b_test", "opening-b.test")):
            tenant = Client.objects.create(schema_name=schema, name=schema)
            self.tenants.append(tenant)
            Domain.objects.create(tenant=tenant, domain=host, is_primary=True)
            with tenant_context(tenant):
                user = get_user_model().objects.create_superuser(username="admin", password="test-local-only!", role="ADMIN", email="admin@example.test")
                get_user_model().objects.create_user(username="cashier", password="test-local-only!", role="CASHIER", is_staff=True)
                Customer.objects.create(pk=1, name="Paper customer", phone="0001")
                Customer.objects.create(pk=2, name="Other customer", phone="0002")
        self.tenant = self.tenants[0]

    def tearDown(self):
        connection.set_schema_to_public()
        for tenant in getattr(self, "tenants", []):
            tenant.delete(force_drop=True)
        super().tearDown()

    def change(self, user, value, expected="0", action="SET", ref=None, customer_id=1):
        return admin_change(customer_id, user, action=action, amount=value, expected_due=expected,
            as_of=timezone.localdate(), notes="Paper book page 7", reference=ref or uuid4(),
            payment_method="CASH" if action == "PAYMENT" else "")

    def test_opening_not_a_sale_cash_or_stock_and_no_join_multiplication(self):
        with tenant_context(self.tenant):
            user = get_user_model().objects.get(username="admin")
            self.change(user, "300000")
            self.change(user, "290000", "300000")
            self.change(user, "10000", "290000", "PAYMENT")
            order = Order.objects.create(customer_id=1, total_amount=D("50000"), amount_paid=D("0"))
            Order.objects.create(customer_id=1, total_amount=D("10000"), amount_paid=D("10000"), payment_status="PAID")
            Order.objects.create(customer_id=1, total_amount=D("20000"), payment_status="UNVERIFIED")
            c = with_customer_balances(Customer.objects.all()).get(pk=1)
            self.assertEqual(c.opening_balance_due, D("280000"))
            self.assertEqual(c.pos_outstanding_balance, D("50000"))
            self.assertEqual(c.outstanding_balance, D("330000"))
            self.assertEqual(c.total_orders, 3)
            self.assertEqual(c.total_spent, D("80000"))
            self.assertEqual(c.unverified_order_count, 1)
            self.assertEqual(D(CustomerSerializer(c).data["outstanding_balance"]), D("330000"))
            self.assertEqual(Order.objects.count(), 3)
            self.assertEqual(OrderPayment.objects.count(), 0)
            balance = customer_balance(order)
            self.assertEqual(D(balance["known_due"]), D("330000"))
            self.assertEqual(D(balance["opening_due"]), D("280000"))
            self.assertIsNone(balance["total_due"])
            result = extended_financials({})
            self.assertEqual(D(result["customer_payment_receipts"]), D("10000"))
            self.assertEqual(D(result["gross_sales"]), D("80000"))
            with self.assertRaises(ProtectedError):
                Customer.objects.get(pk=1).delete()

    def test_permissions_idempotency_overpayment_and_tenant_isolation(self):
        with tenant_context(self.tenant):
            user = get_user_model().objects.get(username="admin")
            cashier = get_user_model().objects.get(username="cashier")
            with self.assertRaises(PermissionDenied):
                self.change(cashier, "100")
            ref = uuid4()
            first = self.change(user, "100", ref=ref)
            again = self.change(user, "100", ref=ref)
            self.assertEqual(first.pk, again.pk)
            with self.assertRaises(ValidationError):
                self.change(user, "200", ref=ref)
            with self.assertRaises(ValidationError):
                self.change(user, "60", "0")
            with self.assertRaises(ValidationError):
                self.change(user, "101", "100", "PAYMENT")
            self.assertEqual(opening_due(1), D("100"))
            self.assertEqual(opening_due(2), D("0"))
            self.assertEqual(OpeningBalanceEntry.objects.count(), 1)
        with tenant_context(self.tenants[1]):
            self.assertEqual(opening_due(1), D("0"))

    def test_checkout_uses_opening_then_pos_debt(self):
        with tenant_context(self.tenant):
            user = get_user_model().objects.get(username="admin")
            self.change(user, "100")
            old = Order.objects.create(customer_id=1, total_amount=D("50"), amount_paid=D("0"))
            with transaction.atomic():
                customer = Customer.objects.select_for_update(no_key=True).get(pk=1)
                old = Order.objects.select_for_update().get(pk=old.pk)
                plan = validated_plan(D("130"), [old], opening_customer=customer)
                new = Order.objects.create(customer=customer,total_amount=D("20"),amount_paid=D("20"),payment_status="PAID")
                settle_old_debts(new, plan, uuid4(), str(user), "")
            self.assertEqual(opening_due(1), D("0"))
            old.refresh_from_db()
            self.assertEqual(old.balance_due, D("20"))
            self.assertEqual(old.payments.get().amount, D("30"))
            detail = receipt_debt_payment(new)
            self.assertEqual(D(detail["opening_balance_paid"]), D("100"))
            self.assertEqual(D(detail["old_debt_paid"]), D("130"))
            self.assertEqual(D(detail["received"]), D("150"))

    def test_admin_view_requires_admin_and_csrf(self):
        with tenant_context(self.tenant):
            admin_user = get_user_model().objects.get(username="admin")
            cashier = get_user_model().objects.get(username="cashier")
            web = WebClient(enforce_csrf_checks=True)
            web.force_login(cashier)
        url = "/admin/sales/customer/1/opening-balance/"
        self.assertEqual(web.get(url, HTTP_HOST="opening-a.test").status_code, 403)
        with tenant_context(self.tenant):
            web.force_login(admin_user)
        response = web.get(url, HTTP_HOST="opening-a.test")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Paper customer")
        self.assertEqual(web.post(url, {"action": "SET", "amount": "100"}, HTTP_HOST="opening-a.test").status_code, 403)

        form = response.context["form"]
        data = {"action": "SET", "amount": "500", "expected_due": "0", "as_of": str(timezone.localdate()),
                "reference": str(form.initial["reference"]), "notes": "Paper ledger page 1",
                "confirmed": "on", "payment_method": "", "csrfmiddlewaretoken": web.cookies["csrftoken"].value}
        self.assertEqual(web.post(url, data, HTTP_HOST="opening-a.test").status_code, 302)
        self.assertEqual(web.post(url, data, HTTP_HOST="opening-a.test").status_code, 302)
        with tenant_context(self.tenant):
            self.assertEqual(opening_due(1), D("500"))
            self.assertEqual(OpeningBalanceEntry.objects.count(), 1)
