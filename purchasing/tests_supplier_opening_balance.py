"""Run on a disposable, local tenant PostgreSQL database only."""
from decimal import Decimal as D
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.db.models.deletion import ProtectedError
from django.test import TransactionTestCase, override_settings, Client as WebClient
from django.utils import timezone
from django_tenants.utils import tenant_context

from customers.models import Client, Domain
from inventory.models import Stock
from products.models import Brand, Category, Product, ProductVariant
from sales.returns_analytics import extended_financials
from .models import Supplier, SupplierOpeningBalanceEntry, SupplierPayment, PurchaseOrder, PurchaseOrderItem
from .opening_balance import admin_change, opening_due, with_opening_balances, balances
from .serializers import SupplierSerializer


@override_settings(ALLOWED_HOSTS=["supplier-opening-a.test", "supplier-opening-b.test"])
class SupplierOpeningBalanceTests(TransactionTestCase):
    def setUp(self):
        cfg = connection.settings_dict
        if cfg.get("HOST") not in ("127.0.0.1", "localhost", "::1", "") or cfg.get("NAME") != "test_footwear_pos_dev":
            self.fail("Safety stop: use disposable local test_footwear_pos_dev only.")
        connection.set_schema_to_public()
        self.tenants = []
        for schema, host in (("supplier_open_a_test", "supplier-opening-a.test"),
                             ("supplier_open_b_test", "supplier-opening-b.test")):
            tenant = Client.objects.create(schema_name=schema, name=schema)
            self.tenants.append(tenant)
            Domain.objects.create(tenant=tenant, domain=host, is_primary=True)
            with tenant_context(tenant):
                get_user_model().objects.create_superuser(username="admin", password="local-test-only!", email="admin@example.test", role="ADMIN")
                get_user_model().objects.create_user(username="cashier", password="local-test-only!", role="CASHIER", is_staff=True)
                Supplier.objects.create(pk=1, name="Paper supplier", email="paper@example.test")
                Supplier.objects.create(pk=2, name="Other supplier", email="other@example.test")
        self.tenant = self.tenants[0]

    def tearDown(self):
        connection.set_schema_to_public()
        for tenant in getattr(self, "tenants", []):
            tenant.delete(force_drop=True)
        super().tearDown()

    def change(self, user, value, expected="0", action="SET", ref=None, supplier_id=1, method=None, date=None):
        return admin_change(supplier_id, user, action=action, amount=value, expected_due=expected,
            as_of=date or timezone.localdate(), notes="Paper book page 7", reference=ref or uuid4(),
            payment_method=method if method is not None else ("CASH" if action == "PAYMENT" else ""))

    def test_opening_not_a_po_or_cash_and_actual_payments_reduce_opening_only(self):
        with tenant_context(self.tenant):
            user = get_user_model().objects.get(username="admin")
            self.change(user, "300000")
            self.change(user, "290000", "300000")
            self.assertEqual(PurchaseOrder.objects.count(), 0)
            self.assertEqual(Stock.objects.count(), 0)
            self.assertEqual(SupplierPayment.objects.count(), 0)
            self.assertEqual(D(extended_financials({})["supplier_payments"]), D("0"))
            self.change(user, "10000", "290000", "PAYMENT")
            self.assertEqual(opening_due(1), D("280000"))
            report = extended_financials({})
            self.assertEqual(D(report["supplier_payments"]), D("10000"))
            self.assertEqual(D(report["supplier_opening_balance_payments"]), D("10000"))
            self.assertEqual(D(report["recorded_trade_cash_flow"]), D("-10000"))
            self.assertEqual(D(report["received_po_value_by_order_date"]), D("0"))
            self.assertEqual(PurchaseOrder.objects.count(), 0)
            self.assertEqual(Stock.objects.count(), 0)
            self.assertEqual(SupplierPayment.objects.count(), 0)
            self.assertEqual(list(SupplierOpeningBalanceEntry.objects.order_by("id").values_list("kind", flat=True)), ["OPENING", "CORRECTION", "PAYMENT"])
            with self.assertRaises(ProtectedError):
                Supplier.objects.get(pk=1).delete()

    def test_known_payable_matches_po_and_ledger_without_double_counting(self):
        with tenant_context(self.tenant):
            user = get_user_model().objects.get(username="admin")
            brand = Brand.objects.create(name="Test")
            category = Category.objects.create(name="Test")
            product = Product.objects.create(name="Test shoe", brand=brand, category=category)
            variant = ProductVariant.objects.create(product=product, sku="OPEN-SKU", wholesale_price=100, retail_price=120)
            self.change(user, "300000")
            for state, verified in [("RECEIVED", True), ("ORDERED", True), ("DRAFT", True), ("CANCELLED", True), ("RECEIVED", False)]:
                order = PurchaseOrder.objects.create(supplier_id=1, status=state, payment_tracking_verified=verified)
                PurchaseOrderItem.objects.create(purchase_order=order, product_variant=variant, quantity=10, unit_cost=D("1000"))
                if state == "RECEIVED" and verified:
                    SupplierPayment.objects.create(purchase_order=order, amount=D("2000"), reference="test")
            self.change(user, "50000", "300000", "PAYMENT")
            supplier = with_opening_balances(Supplier.objects.all()).get(pk=1)
            self.assertEqual(balances(supplier), (D("250000"), D("18000"), D("268000"), 1))
            data = SupplierSerializer(supplier).data
            self.assertEqual(D(data["total_payable"]), D("268000"))
            self.assertEqual(D(data["opening_balance_due"]), D("250000"))
            self.assertEqual(data["unverified_po_count"], 1)
            serializer = SupplierSerializer(supplier, data={"opening_balance_due": "0", "total_payable": "0"}, partial=True)
            self.assertTrue(serializer.is_valid(), serializer.errors)
            serializer.save()
            self.assertEqual(opening_due(1), D("250000"))
            self.assertEqual(PurchaseOrder.objects.count(), 5)
            self.assertEqual(SupplierPayment.objects.count(), 1)
            self.assertEqual(D(extended_financials({})["supplier_payments"]), D("52000"))

    def test_permissions_retry_stale_overpayment_and_tenant_isolation(self):
        with tenant_context(self.tenant):
            user = get_user_model().objects.get(username="admin")
            cashier = get_user_model().objects.get(username="cashier")
            with self.assertRaises(PermissionDenied):
                self.change(cashier, "100")
            ref = uuid4()
            self.assertEqual(self.change(user, "100", ref=ref).pk, self.change(user, "100", ref=ref).pk)
            for args in [("200", "0", "SET", ref), ("60", "0", "SET", None), ("101", "100", "PAYMENT", None), ("0", "100", "PAYMENT", None), ("NaN", "100", "SET", None)]:
                with self.assertRaises(ValidationError):
                    self.change(user, *args)
            with self.assertRaises(ValidationError):
                self.change(user, "50", "100", "PAYMENT", method="")
            with self.assertRaises(ValidationError):
                self.change(user, "200", "100", method="CASH")
            self.assertEqual(opening_due(1), D("100"))
            self.assertEqual(opening_due(2), D("0"))
            self.assertEqual(SupplierOpeningBalanceEntry.objects.count(), 1)
        with tenant_context(self.tenants[1]):
            self.assertEqual(opening_due(1), D("0"))

    def test_admin_page_csrf_and_idempotent_submit(self):
        web = WebClient(enforce_csrf_checks=True)
        with tenant_context(self.tenant):
            admin_user = get_user_model().objects.get(username="admin")
            web.force_login(get_user_model().objects.get(username="cashier"))
        url = "/admin/purchasing/supplier/1/opening-balance/"
        host = "supplier-opening-a.test"
        self.assertEqual(web.get(url, HTTP_HOST=host).status_code, 403)
        with tenant_context(self.tenant):
            web.force_login(admin_user)
        response = web.get(url, HTTP_HOST=host)
        self.assertContains(response, "Paper supplier")
        self.assertEqual(web.post(url, {"action": "SET", "amount": "100"}, HTTP_HOST=host).status_code, 403)
        data = {"action": "SET", "amount": "500", "expected_due": "0", "as_of": str(timezone.localdate()),
                "reference": str(response.context["form"].initial["reference"]), "notes": "Paper ledger page 1",
                "confirmed": "on", "payment_method": "", "csrfmiddlewaretoken": web.cookies["csrftoken"].value}
        self.assertEqual(web.post(url, data, HTTP_HOST=host).status_code, 302)
        self.assertEqual(web.post(url, data, HTTP_HOST=host).status_code, 302)
        with tenant_context(self.tenant):
            self.assertEqual(opening_due(1), D("500"))
            self.assertEqual(SupplierOpeningBalanceEntry.objects.count(), 1)
