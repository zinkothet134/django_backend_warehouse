"""Local disposable PostgreSQL integration: tenant isolation and role checks."""
import base64
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django_tenants.utils import tenant_context
from PIL import Image
from rest_framework.test import APIClient

from customers.models import Client, Domain
from .models import Product, ProductPhoto, ProductVariant


@override_settings(ALLOWED_HOSTS=["photo-a.test", "photo-b.test"])
class ProductPhotoApiTests(TransactionTestCase):
    def setUp(self):
        cfg = connection.settings_dict
        if cfg.get("HOST") not in ("127.0.0.1", "localhost", "::1", "") or cfg.get("NAME") != "test_footwear_pos_dev":
            self.fail("Safety stop: only local disposable test_footwear_pos_dev.")
        connection.set_schema_to_public()
        self.a = Client.objects.create(schema_name="photo_a_test", name="Synthetic A")
        self.b = Client.objects.create(schema_name="photo_b_test", name="Synthetic B")
        self.api = APIClient()
        for tenant, host in [(self.a, "photo-a.test"), (self.b, "photo-b.test")]:
            Domain.objects.create(domain=host, tenant=tenant, is_primary=True)
            with tenant_context(tenant):
                for username, role in [("testadmin", "ADMIN"), ("testwarehouse", "WAREHOUSE"), ("testcashier", "CASHIER"), ("testsales", "SALES")]:
                    get_user_model().objects.create_user(
                        username=username, email=username + "@example.test",
                        password="Test-photo-only!", role=role,
                    )
                product = Product.objects.create(id=500, name=tenant.name)
                ProductVariant.objects.create(product=product, sku="SHOE-1", cost_price=100, wholesale_price=200, retail_price=300)
                Product.objects.create(id=501, name="Archived", is_active=False)

    def tearDown(self):
        connection.set_schema_to_public()
        for tenant in (getattr(self, "a", None), getattr(self, "b", None)):
            if tenant:
                tenant.delete(force_drop=True)
        super().tearDown()

    def login(self, host, username):
        response = self.api.post("/api/accounts/login/", {
            "username": username, "password": "Test-photo-only!",
        }, format="json", HTTP_HOST=host)
        self.assertEqual(response.status_code, 200)
        return {"HTTP_HOST": host, "HTTP_AUTHORIZATION": "Bearer " + response.data["access"]}

    def photo(self, color="red"):
        buf = BytesIO()
        Image.new("RGB", (400, 600), color).save(buf, format="JPEG")
        return SimpleUploadedFile("shoe.jpg", buf.getvalue(), content_type="image/jpeg")

    def test_photo_crud_and_isolation(self):
        url = "/api/products/catalog/500/photo/"
        thumbs = "/api/products/photos/thumbnails/"
        admin = self.login("photo-a.test", "testadmin")
        other = self.login("photo-b.test", "testadmin")
        self.assertEqual(self.api.get(url, **admin).status_code, 404)
        self.assertEqual(self.api.put(url, {"image": self.photo()}, format="multipart", **admin).status_code, 200)
        result = self.api.get(url, **admin)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result["Content-Type"], "image/jpeg")
        self.assertIn("no-store", result["Cache-Control"])
        original = result.content
        result = self.api.get(thumbs, {"ids": "500,501,999"}, **admin)
        self.assertEqual(result.status_code, 200)
        self.assertEqual([p["product_id"] for p in result.data["photos"]], [500])
        with Image.open(BytesIO(base64.b64decode(result.data["photos"][0]["jpeg"]))) as image:
            self.assertLessEqual(max(image.size), 320)
        self.assertEqual(self.api.get(url, **other).status_code, 404)
        self.assertEqual(self.api.get(thumbs, {"ids": "500"}, **other).data["photos"], [])
        self.assertIn(self.api.get(url, **{**admin, "HTTP_HOST": "photo-b.test"}).status_code, (401, 403))
        self.assertIn(self.api.get(url, HTTP_HOST="photo-a.test").status_code, (401, 403))
        for name in ("testwarehouse", "testcashier", "testsales"):
            staff = self.login("photo-a.test", name)
            self.assertEqual(self.api.get(url, **staff).status_code, 200)
            self.assertEqual(self.api.put(url, {"image": self.photo()}, format="multipart", **staff).status_code, 403)
            self.assertEqual(self.api.delete(url, **staff).status_code, 403)
        self.assertEqual(self.api.put(url, {"image": SimpleUploadedFile("bad.jpg", b"broken")}, format="multipart", **admin).status_code, 400)
        self.assertEqual(self.api.get(url, **admin).content, original)
        self.assertEqual(self.api.put(url, {"image": self.photo("blue")}, format="multipart", **admin).status_code, 200)
        self.assertNotEqual(self.api.get(url, **admin).content, original)
        self.assertEqual(self.api.get(thumbs, {"ids": "500,no"}, **admin).status_code, 400)
        self.assertEqual(self.api.delete(url, **admin).status_code, 204)
        self.assertEqual(self.api.delete(url, **admin).status_code, 204)
        self.assertEqual(self.api.get(url, **admin).status_code, 404)
        with tenant_context(self.a):
            self.assertFalse(ProductPhoto.objects.exists())
            variant = ProductVariant.objects.get(sku="SHOE-1")
            self.assertEqual(variant.cost_price, 100)
            self.assertEqual(variant.wholesale_price, 200)
            self.assertEqual(variant.retail_price, 300)
