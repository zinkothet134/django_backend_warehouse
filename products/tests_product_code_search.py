"""End-to-end POS P-code lookup tests on disposable local tenant schemas."""
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django_tenants.utils import tenant_context
from rest_framework.test import APIClient

from customers.models import Client, Domain
from inventory.models import Stock, WarehouseLocation
from .models import Product, ProductVariant

BASE = "/api/products/variants/"


@override_settings(ALLOWED_HOSTS=["pcode-a.test", "pcode-b.test"])
class ProductCodeSearchTests(TransactionTestCase):
    def setUp(self):
        cfg = connection.settings_dict
        if cfg.get("HOST") not in ("127.0.0.1", "localhost", "::1", "") or cfg.get("NAME") != "test_footwear_pos_dev":
            self.fail("Safety stop: use disposable local test_footwear_pos_dev only.")
        connection.set_schema_to_public()
        self.tenants = []
        self.client = APIClient()
        for schema, host in (("pcode_a_test", "pcode-a.test"), ("pcode_b_test", "pcode-b.test")):
            tenant = Client.objects.create(schema_name=schema, name=schema)
            self.tenants.append(tenant)
            Domain.objects.create(tenant=tenant, domain=host, is_primary=True)
            with tenant_context(tenant):
                get_user_model().objects.create_user(
                    username="cashier", email="cashier@example.test",
                    password="Pcode-local-test-only!", role="CASHIER"
                )
                product = Product.objects.create(pk=50, name="Exact product" if schema == "pcode_a_test" else "Other tenant")
                other = Product.objects.create(pk=500, name="Other product")
                archived = Product.objects.create(pk=51, name="Archived product", is_active=False)
                variants = ProductVariant.objects.bulk_create([
                    ProductVariant(product=product, sku=f"EXACT-{i:03d}", wholesale_price=6000, retail_price=7000)
                    for i in range(23)
                ])
                collision = ProductVariant.objects.create(product=other, sku="P-50", wholesale_price=8888, retail_price=9000)
                ProductVariant.objects.create(product=archived, sku="ARCHIVED", wholesale_price=1, retail_price=1)
                location = WarehouseLocation.objects.create(name="Warehouse")
                Stock.objects.create(variant=variants[0], location=location, quantity_on_hand=15)
                if schema == "pcode_a_test":
                    self.variant_ids = {v.pk for v in variants}
                    self.collision = collision.pk

    def tearDown(self):
        connection.set_schema_to_public()
        for tenant in getattr(self, "tenants", []):
            tenant.delete(force_drop=True)
        super().tearDown()

    def login(self, host):
        response = self.client.post("/api/accounts/login/", {"username":"cashier","password":"Pcode-local-test-only!"}, format="json", HTTP_HOST=host)
        self.assertEqual(response.status_code, 200)
        return {"HTTP_HOST":host,"HTTP_AUTHORIZATION":"Bearer "+response.data["access"]}

    def test_exact_parent_code_pagination_and_preserved_generic_search(self):
        auth = self.login("pcode-a.test")
        first = self.client.get(BASE, {"product_code":"P-50","page":1}, **auth)
        second = self.client.get(BASE, {"product_code":"P-50","page":2}, **auth)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.data["count"], 23)
        self.assertIsNotNone(first.data["next"])
        self.assertIsNone(second.data["next"])
        records = first.data["results"] + second.data["results"]
        self.assertEqual({v["id"] for v in records}, self.variant_ids)
        self.assertTrue(all(v["product"] == 50 and v["product_name"] == "Exact product" for v in records))
        self.assertEqual(sum(v["stock"] for v in records), 15)
        for code in ("p50","P-050","P-၅၀"):
            r = self.client.get(BASE, {"product_code":code,"page_size":100}, **auth)
            self.assertEqual(r.status_code, 200)
            self.assertEqual({v["id"] for v in r.data["results"]}, self.variant_ids)
        # A genuine SKU matching the P-code syntax remains discoverable by the
        # scanner's ordinary search parameter, without being misclassified.
        sku = self.client.get(BASE, {"search":"P-50"}, **auth)
        self.assertEqual({v["id"] for v in sku.data["results"]}, {self.collision})
        other = self.client.get(BASE, {"product_code":"P-500"}, **auth)
        self.assertEqual({v["id"] for v in other.data["results"]}, {self.collision})
        for code in ("P-51", "P-999", "P-0", "P-9223372036854775808", "bad"):
            r = self.client.get(BASE, {"product_code":code}, **auth)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.data["count"], 0)
        regular = self.client.get(BASE, {"search":"Exact product","page_size":100}, **auth)
        self.assertEqual({v["id"] for v in regular.data["results"]}, self.variant_ids)

    def test_tenant_scope_and_authentication(self):
        a = self.login("pcode-a.test")
        b = self.login("pcode-b.test")
        result = self.client.get(BASE, {"product_code":"P-50"}, **b)
        self.assertEqual(result.status_code, 200)
        self.assertTrue(all(v["product_name"] == "Other tenant" for v in result.data["results"]))
        wrong = self.client.get(BASE, {"product_code":"P-50"}, **{**a,"HTTP_HOST":"pcode-b.test"})
        self.assertIn(wrong.status_code, (401,403))
        self.assertIn(self.client.get(BASE, {"product_code":"P-50"}, HTTP_HOST="pcode-a.test").status_code, (401,403))
