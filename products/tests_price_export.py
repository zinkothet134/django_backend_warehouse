"""Integration tests: run only on disposable local PostgreSQL."""
from io import BytesIO

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django_tenants.utils import tenant_context
from openpyxl import load_workbook
from rest_framework.test import APIClient

from customers.models import Client, Domain
from .models import Attribute, AttributeValue, Product, ProductVariant
from .price_export_files import HEADERS


URL = "/api/products/price-list/export/"


@override_settings(ALLOWED_HOSTS=["price-a.test", "price-b.test"])
class PriceExportTests(TransactionTestCase):
    def setUp(self):
        cfg = connection.settings_dict
        if cfg.get("HOST") not in ("127.0.0.1", "localhost", "::1", "") or cfg.get("NAME") != "test_footwear_pos_dev":
            self.fail("Safety stop: only local disposable test_footwear_pos_dev.")
        connection.set_schema_to_public()
        self.a = Client.objects.create(schema_name="price_a_test", name="Synthetic A")
        self.b = Client.objects.create(schema_name="price_b_test", name="Synthetic B")
        self.api = APIClient()
        for tenant, host, name in [(self.a, "price-a.test", "Tenant A"), (self.b, "price-b.test", "Tenant B")]:
            Domain.objects.create(domain=host, tenant=tenant, is_primary=True)
            with tenant_context(tenant):
                for username, role in [("testadmin", "ADMIN"), ("testwarehouse", "WAREHOUSE"), ("testcashier", "CASHIER"), ("testsales", "SALES")]:
                    get_user_model().objects.create_user(
                        username=username, email=username + "@example.test",
                        password="Test-export-only!", role=role,
                    )
                product = Product.objects.create(name=name)
                attr = Attribute.objects.create(name="Shoe")
                choice = AttributeValue.objects.create(attribute=attr, value="40")
                # More than the ordinary 20-item catalog page.
                qty = 24 if tenant == self.a else 1
                for i in range(qty):
                    variant = ProductVariant.objects.create(
                        product=product, sku=f"{i:05d}", cost_price="1000.50",
                        wholesale_price="2000.00", retail_price="2500.00",
                    )
                    variant.attribute_values.add(choice)
                ProductVariant.objects.create(
                    product=product, sku="INACTIVE", cost_price=1,
                    wholesale_price=2, retail_price=3, is_active=False,
                )
                archived = Product.objects.create(name="Archived", is_active=False)
                ProductVariant.objects.create(
                    product=archived, sku="ARCHIVED", cost_price=1, wholesale_price=2, retail_price=3,
                )

    def tearDown(self):
        connection.set_schema_to_public()
        for tenant in (getattr(self, "a", None), getattr(self, "b", None)):
            if tenant:
                tenant.delete(force_drop=True)
        super().tearDown()

    def login(self, host, username):
        response = self.api.post("/api/accounts/login/", {
            "username": username, "password": "Test-export-only!",
        }, format="json", HTTP_HOST=host)
        self.assertEqual(response.status_code, 200)
        return {"HTTP_HOST": host, "HTTP_AUTHORIZATION": "Bearer " + response.data["access"]}

    def workbook_rows(self, response, language):
        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml.sheet", response["Content-Type"])
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn("no-store", response["Cache-Control"])
        wb = load_workbook(BytesIO(response.content))
        try:
            rows = list(wb.active.values)
            self.assertEqual(rows[0], HEADERS[language])
            return rows[1:]
        finally:
            wb.close()

    def test_export_all_active_rows_permissions_and_tenant_isolation(self):
        a = self.login("price-a.test", "testadmin")
        b = self.login("price-b.test", "testadmin")
        before = self.api.get(URL, {"lang": "my"}, **a)
        rows = self.workbook_rows(before, "my")
        self.assertEqual(len(rows), 24)
        self.assertTrue(all(r[0] == "Tenant A" and r[3] == "Shoe: 40" for r in rows))
        self.assertEqual(rows[0][2], "00000")
        self.assertEqual(rows[0][4:], (1000.50, 2000, 2500))
        self.assertEqual(self.workbook_rows(self.api.get(URL, **b), "en")[0][0], "Tenant B")
        self.assertEqual(len(self.workbook_rows(self.api.get(URL, **b), "en")), 1)
        self.assertIn(self.api.get(URL, **{**a, "HTTP_HOST": "price-b.test"}).status_code, (401, 403))
        self.assertIn(self.api.get(URL, HTTP_HOST="price-a.test").status_code, (401, 403))
        for name in ("testwarehouse", "testcashier", "testsales"):
            self.assertEqual(self.api.get(URL, **self.login("price-a.test", name)).status_code, 403)
        self.assertEqual(self.api.get(URL, {"lang": "invalid"}, **a).status_code, 400)
        self.assertEqual(self.api.post(URL, {}, **a).status_code, 405)
        with tenant_context(self.a):
            self.assertEqual(ProductVariant.objects.count(), 26)
