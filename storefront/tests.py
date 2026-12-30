"""Disposable two-tenant local PostgreSQL tests. Never run against production."""
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TransactionTestCase, override_settings, RequestFactory
from django_tenants.utils import tenant_context
from rest_framework.test import APIClient

from customers.models import Client, Domain
from products.models import Product, ProductVariant, Brand, Category, ProductPhoto, Attribute, AttributeValue
from inventory.models import Stock, WarehouseLocation
from sales.models import Customer, Order
from .models import ShopConfiguration, WholesaleAccess
from .security import rotate_code, can_manage
from .cors import allow_shop_origin


@override_settings(ALLOWED_HOSTS=["shop-a.test", "shop-b.test"], SHOP_FRONTEND_ORIGINS=["https://shop.example.test"])
class StorefrontTests(TransactionTestCase):
    def setUp(self):
        cfg = connection.settings_dict
        if cfg.get("HOST") not in ("127.0.0.1", "localhost", "::1", "") or cfg.get("NAME") != "test_footwear_pos_dev":
            self.fail("Safety stop: use disposable local test_footwear_pos_dev only.")
        connection.set_schema_to_public()
        self.tenants = []
        for schema, host in [("shop_a_test", "shop-a.test"), ("shop_b_test", "shop-b.test")]:
            tenant = Client.objects.create(schema_name=schema, name=schema)
            self.tenants.append(tenant)
            Domain.objects.create(tenant=tenant, domain=host, is_primary=True)
        self.a, self.b = self.tenants
        self.web = APIClient()
        with tenant_context(self.a):
            self.config = ShopConfiguration.objects.create(shop_name="Test footwear", enabled=True, contact_phone="09123456789")
            brand = Brand.objects.create(name="India")
            category = Category.objects.create(name="Footwear")
            self.product = Product.objects.create(name="ဖိနပ်", brand=brand, category=category)
            self.sku = ProductVariant.objects.create(product=self.product, sku="SECRET-SKU", barcode="PRIVATE-BARCODE",
                cost_price="4321", wholesale_price="8000", retail_price="10000", online_wholesale_pack_size=4)
            self.unpriced = ProductVariant.objects.create(product=self.product, sku="UNPRICED", cost_price="6", wholesale_price="0", retail_price="0")
            ProductVariant.objects.create(product=self.product, sku="INACTIVE", is_active=False, wholesale_price="3", retail_price="4")
            attr = Attribute.objects.create(name="Size")
            self.sku.attribute_values.add(AttributeValue.objects.create(attribute=attr, value="42"))
            self.sku.attribute_values.add(AttributeValue.objects.create(attribute=Attribute.objects.create(name="Color"), value="Blue"))
            loc = WarehouseLocation.objects.create(name="Real store", is_active=True)
            inactive_location = WarehouseLocation.objects.create(name="Closed", is_active=False)
            Stock.objects.create(variant=self.sku, location=loc, quantity_on_hand=4)
            Stock.objects.create(variant=self.unpriced, location=inactive_location, quantity_on_hand=99)
            ProductPhoto.objects.create(product=self.product, image_jpeg=b"full-test-jpeg", thumbnail_jpeg=b"thumb-test-jpeg")
            self.hidden = Product.objects.create(name="Private", brand=brand, category=category)
            ProductVariant.objects.create(product=self.hidden, sku="HIDDEN", wholesale_price="5", retail_price="10")
            ProductPhoto.objects.create(product=self.hidden, image_jpeg=b"hidden", thumbnail_jpeg=b"hidden")
            self.config.hidden_products.add(self.hidden)
            inactive = Product.objects.create(name="Inactive product", is_active=False)
            ProductVariant.objects.create(product=inactive, sku="HIDDEN2", wholesale_price="5", retail_price="10")
            Product.objects.create(name="No variants")
            customer = Customer.objects.create(name="Private customer", phone="090000001")
            access = WholesaleAccess(customer=customer, approved=True)
            self.code = rotate_code(access)
            access.save()
            self.access_id = access.pk
            inactive_access = WholesaleAccess(customer=Customer.objects.create(name="Not approved"), approved=False)
            self.unapproved_code = rotate_code(inactive_access)
            inactive_access.save()
        with tenant_context(self.b):
            ShopConfiguration.objects.create(shop_name="Other store", enabled=True)
            product = Product.objects.create(pk=self.product.pk, name="Other tenant product")
            ProductVariant.objects.create(product=product, sku="OTHER", wholesale_price="500", retail_price="700")
            # The same numeric access ID must not make a signed token valid on another tenant.
            other = WholesaleAccess(pk=self.access_id, customer=Customer.objects.create(name="Other customer"), approved=True)
            rotate_code(other)
            other.save()

    def tearDown(self):
        connection.set_schema_to_public()
        for tenant in getattr(self, "tenants", []):
            tenant.delete(force_drop=True)
        super().tearDown()

    def get(self, path, token=None, host="shop-a.test", data=None, **kwargs):
        if token is not None:
            kwargs["HTTP_AUTHORIZATION"] = "Shop " + token
        return self.web.get("/api/shop/" + path, data or {}, HTTP_HOST=host, **kwargs)

    def login(self, code=None, host="shop-a.test"):
        return self.web.post("/api/shop/login/", {"code": code or self.code}, format="json", HTTP_HOST=host)

    def test_public_projection_search_prices_and_availability(self):
        r = self.get("products/")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["count"], 1)
        self.assertEqual(r.data["price_type"], "retail")
        product = r.data["results"][0]
        self.assertEqual(set(product), {"id", "code", "name", "brand", "category", "has_photo", "variants"})
        rows = {v["sku"]: v for v in product["variants"]}
        self.assertEqual(set(rows), {"SECRET-SKU", "UNPRICED"})
        self.assertEqual(set(rows["SECRET-SKU"]), {"id", "sku", "attributes", "unit_price", "in_stock"})
        self.assertEqual(rows["SECRET-SKU"]["unit_price"], "10000.00")
        self.assertTrue(rows["SECRET-SKU"]["in_stock"])
        self.assertIsNone(rows["UNPRICED"]["unit_price"])
        self.assertFalse(rows["UNPRICED"]["in_stock"])
        self.assertNotIn("4321", str(r.data))
        self.assertNotIn("PRIVATE-BARCODE", str(r.data))
        self.assertNotIn("8000.00", str(r.data))
        self.assertNotIn("Private customer", str(r.data))
        self.assertIn("no-store", r["Cache-Control"])
        self.assertIn("Authorization", r["Vary"])
        for search in [f"P-{self.product.pk}", "SECRET-SKU", "ဖိနပ်", "42", "Blue"]:
            self.assertEqual(self.get("products/", data={"search": search}).data["count"], 1)
        self.assertEqual(self.get("products/", data={"search": "HIDDEN"}).data["count"], 0)
        self.assertEqual(self.get("products/", data={"search": "x"*121}).status_code, 400)
        self.assertEqual(self.get("products/", data={"brand": "bad"}).status_code, 400)
        self.assertEqual(self.get("info/").data["categories"][0]["name"], "Footwear")

    def test_wholesale_only_approved_revocation_and_cross_tenant(self):
        self.assertEqual(self.login(self.unapproved_code).status_code, 401)
        self.assertEqual(self.login("wrong").status_code, 401)
        response = self.login()
        self.assertEqual(response.status_code, 200)
        token = response.data["token"]
        self.assertEqual(response.data["expires_in"], 7200)
        listing = self.get("products/", token).data
        self.assertEqual(listing["price_type"], "wholesale")
        self.assertEqual(listing["results"][0]["variants"][0]["unit_price"], "8000.00")
        self.assertEqual(self.get("info/", token).data["price_type"], "wholesale")
        self.assertEqual(self.get("products/", token, host="shop-b.test").status_code, 401)
        self.assertEqual(self.login(host="shop-b.test").status_code, 401)
        self.assertEqual(self.get("products/", host="shop-b.test").data["results"][0]["name"], "Other tenant product")
        self.assertEqual(self.get("products/", token+"bad").status_code, 401)
        self.assertEqual(self.get("products/", HTTP_AUTHORIZATION="Bearer staff-token").status_code, 401)
        with tenant_context(self.a):
            access = WholesaleAccess.objects.get(pk=self.access_id)
            access.approved = False
            access.save()
        self.assertEqual(self.get("products/", token).status_code, 401)
        with tenant_context(self.a):
            access = WholesaleAccess.objects.get(pk=self.access_id)
            access.approved = True
            new_code = rotate_code(access)
            access.save()
        self.assertEqual(self.login().status_code, 401)
        self.assertEqual(self.get("products/", token).status_code, 401)
        self.assertEqual(self.login(new_code).status_code, 200)

    def test_hidden_disabled_and_photo_guards(self):
        self.assertEqual(self.get(f"products/{self.hidden.pk}/").status_code, 404)
        self.assertEqual(self.get(f"photos/{self.hidden.pk}/").status_code, 404)
        image = self.get(f"photos/{self.product.pk}/")
        self.assertEqual(image.content, b"thumb-test-jpeg")
        self.assertEqual(image["Content-Type"], "image/jpeg")
        self.assertEqual(self.get(f"photos/{self.product.pk}/", data={"size":"full"}).content, b"full-test-jpeg")
        with tenant_context(self.a):
            self.config.enabled = False
            self.config.save()
        self.assertEqual(self.get("products/").status_code, 404)
        self.assertEqual(self.get("info/").status_code, 404)
        self.assertEqual(self.login().status_code, 404)
        self.assertEqual(self.get(f"photos/{self.product.pk}/").status_code, 404)
        self.assertEqual(self.get("products/", host="shop-b.test").status_code, 200)

    def test_read_only_limit_and_scoped_cors(self):
        with tenant_context(self.a):
            before = list(Stock.objects.order_by("pk").values_list("pk", "quantity_on_hand"))
            self.assertEqual(Order.objects.count(), 0)
            user = get_user_model().objects.create_user(username="cashier", role="CASHIER", is_staff=True)
            request = RequestFactory().get("/")
            request.user = user
            self.assertFalse(can_manage(request))
            user.role = "ADMIN"
            self.assertTrue(can_manage(request))
        self.assertEqual(self.web.post("/api/shop/products/", {}, format="json", HTTP_HOST="shop-a.test").status_code, 405)
        self.get("products/")
        with tenant_context(self.a):
            self.assertEqual(before, list(Stock.objects.order_by("pk").values_list("pk", "quantity_on_hand")))
            self.assertEqual(Order.objects.count(), 0)
        request = RequestFactory().get("/api/shop/products/", HTTP_ORIGIN="https://shop.example.test")
        self.assertTrue(allow_shop_origin(None, request))
        request = RequestFactory().get("/api/products/catalog/", HTTP_ORIGIN="https://shop.example.test")
        self.assertFalse(allow_shop_origin(None, request))
        request = RequestFactory().get("/api/shop/products/", HTTP_ORIGIN="https://other.example.test")
        self.assertFalse(allow_shop_origin(None, request))

    def test_admin_add_and_rotate_reveal_code_in_noncached_response(self):
        from django.contrib.messages import get_messages
        from .security import digest

        with tenant_context(self.a):
            admin_user = get_user_model().objects.create_superuser(
                username="shop-admin", email="shop-admin@example.test",
                password="test-only-password", role="ADMIN",
            )
            customer = Customer.objects.create(name="New approved customer")
            self.web.force_login(admin_user)
        add_url = "/admin/storefront/wholesaleaccess/add/"
        response = self.web.post(add_url, {
            "customer": customer.pk, "approved": "on", "_save": "Save",
        }, HTTP_HOST="shop-a.test")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "storefront/admin/access_code.html")
        code = response.context_data["access_code"]
        self.assertTrue(code.startswith("CHUE-"))
        self.assertContains(response, "Copy Access Code")
        self.assertContains(response, code)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertNotIn("Location", response)
        self.assertNotIn(code, str(response.cookies))
        self.assertFalse(any(code in str(m) for m in get_messages(response.wsgi_request)))
        with tenant_context(self.a):
            access = WholesaleAccess.objects.get(customer_id=customer.pk)
            self.assertEqual(access.code_digest, digest(code))
            self.assertNotEqual(access.code_digest, code)
            access_id = access.pk
        login_response = self.login(code)
        self.assertEqual(login_response.status_code, 200)
        old_token = login_response.data["token"]

        api_url = f"/admin/storefront/wholesaleaccess/{access_id}/change/"
        page = self.web.get(api_url, HTTP_HOST="shop-a.test")
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, code)
        normal = self.web.post(api_url, {
            "approved": "on", "_continue": "Save and continue editing",
        }, HTTP_HOST="shop-a.test")
        self.assertEqual(normal.status_code, 302)
        self.assertEqual(self.login(code).status_code, 200)

        rotated = self.web.post(api_url, {
            "approved": "on", "rotate_access_code": "on",
            "_continue": "Save and continue editing",
        }, HTTP_HOST="shop-a.test")
        self.assertEqual(rotated.status_code, 200)
        self.assertTemplateUsed(rotated, "storefront/admin/access_code.html")
        new_code = rotated.context_data["access_code"]
        self.assertNotEqual(new_code, code)
        self.assertContains(rotated, new_code)
        self.assertNotContains(rotated, code)
        self.assertEqual(rotated.context_data["continue_url"], api_url)
        self.assertEqual(self.login(code).status_code, 401)
        self.assertEqual(self.get("products/", token=old_token).status_code, 401)
        self.assertEqual(self.login(new_code).status_code, 200)
        with tenant_context(self.a):
            access.refresh_from_db()
            self.assertEqual(access.code_digest, digest(new_code))
        self.assertNotContains(self.web.get(api_url, HTTP_HOST="shop-a.test"), new_code)

    def test_cashier_cannot_generate_or_reveal_admin_access_code(self):
        from django.contrib.auth.models import Permission

        with tenant_context(self.a):
            cashier = get_user_model().objects.create_user(
                username="shop-cashier", role="CASHIER", is_staff=True,
            )
            cashier.user_permissions.add(*Permission.objects.filter(
                content_type__app_label="storefront",
            ))
            self.web.force_login(cashier)
            access = WholesaleAccess.objects.get(pk=self.access_id)
            initial_digest = access.code_digest
        url = f"/admin/storefront/wholesaleaccess/{self.access_id}/change/"
        response = self.web.post(url, {
            "approved": "on", "rotate_access_code": "on", "_save": "Save",
        }, HTTP_HOST="shop-a.test")
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, self.code, status_code=403)
        with tenant_context(self.a):
            access.refresh_from_db()
            self.assertEqual(access.code_digest, initial_digest)

    def online_setup(self):
        from django.core.cache import cache
        cache.clear()
        with tenant_context(self.a):
            ShopConfiguration.objects.filter(pk=1).update(orders_enabled=True)
            return get_user_model().objects.create_user(username="online-admin", role="ADMIN", is_staff=True)

    def online_payload(self, **changes):
        import uuid
        data = {"reference": str(uuid.uuid4()), "price_type": "retail", "customer_name": "New shopper",
                "customer_phone": "09123456781", "customer_address": "Mandalay",
                "lines": [{"variant": self.sku.pk, "quantity": 2, "unit_price": "10000.00"}]}
        data.update(changes)
        return data

    def online_submit(self, data, token=None):
        kw = {"HTTP_AUTHORIZATION": "Shop " + token} if token else {}
        return self.web.post("/api/shop/orders/", data, format="json", HTTP_HOST="shop-a.test", **kw)

    def online_review(self, pk, action="approve"):
        return self.web.post(f"/api/shop/staff/orders/{pk}/review/", {"action": action},
                             format="json", HTTP_HOST="shop-a.test")

    def test_online_disabled_and_forged_price(self):
        from .models import OnlineOrder
        data = self.online_payload()
        self.assertEqual(self.online_submit(data).status_code, 403)
        self.online_setup()
        data["lines"][0]["unit_price"] = "0.01"
        self.assertEqual(self.online_submit(data).status_code, 409)
        data["lines"][0]["unit_price"] = "8000.00"
        data["price_type"] = "wholesale"
        self.assertEqual(self.online_submit(data).status_code, 409)
        with tenant_context(self.a):
            self.assertEqual(OnlineOrder.objects.count(), 0)
            self.assertEqual(Order.objects.count(), 0)

    def test_online_pending_idempotent_then_unpaid_sale(self):
        from .models import OnlineOrder
        from sales.models import OrderPayment
        admin = self.online_setup()
        data = self.online_payload()
        r = self.online_submit(data)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.online_submit(data).data, r.data)
        pk = r.data["number"]
        self.assertEqual(r.data["status"], "PENDING")
        with tenant_context(self.a):
            self.assertEqual(OnlineOrder.objects.count(), 1)
            self.assertEqual(Order.objects.count(), 0)
            self.assertEqual(Stock.objects.get(variant=self.sku).quantity_on_hand, 4)
            self.assertFalse(Customer.objects.filter(phone=data["customer_phone"]).exists())
        self.assertIn(self.online_review(pk).status_code, (401, 403))
        self.web.force_authenticate(user=admin)
        r = self.online_review(pk)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["status"], "APPROVED")
        self.assertEqual(self.online_review(pk).data["sale_id"], r.data["sale_id"])
        with tenant_context(self.a):
            order = Order.objects.get()
            self.assertEqual(order.payment_status, "UNPAID")
            self.assertEqual(order.amount_paid, 0)
            self.assertEqual(order.total_amount, 20000)
            self.assertEqual(OrderPayment.objects.count(), 0)
            self.assertEqual(Stock.objects.get(variant=self.sku).quantity_on_hand, 2)

    def test_online_price_change_and_reject_leave_stock_unchanged(self):
        from .models import OnlineOrder
        admin = self.online_setup()
        pk = self.online_submit(self.online_payload()).data["number"]
        with tenant_context(self.a):
            ProductVariant.objects.filter(pk=self.sku.pk).update(retail_price="12000")
        self.web.force_authenticate(user=admin)
        self.assertEqual(self.online_review(pk).status_code, 409)
        self.assertEqual(self.online_review(pk, "reject").status_code, 200)
        self.assertEqual(self.online_review(pk).status_code, 409)
        with tenant_context(self.a):
            self.assertEqual(OnlineOrder.objects.get(pk=pk).status, "REJECTED")
            self.assertEqual(Order.objects.count(), 0)
            self.assertEqual(Stock.objects.get(variant=self.sku).quantity_on_hand, 4)

    def test_online_wholesale_identity_revocation_and_tenant_status(self):
        admin = self.online_setup()
        token = self.login().data["token"]
        data = self.online_payload(price_type="wholesale")
        data["lines"][0].update(unit_price="8000.00", quantity=4, pack_size=4)
        r = self.online_submit(data, token)
        self.assertEqual(r.status_code, 201, r.content)
        pk = r.data["number"]
        self.assertEqual(self.web.post("/api/shop/order-status/", {"reference": data["reference"]},
            format="json", HTTP_HOST="shop-b.test").status_code, 404)
        status = self.web.post("/api/shop/order-status/", {"reference": data["reference"]},
            format="json", HTTP_HOST="shop-a.test")
        self.assertEqual(set(status.data), {"reference", "number", "status"})
        with tenant_context(self.a):
            WholesaleAccess.objects.filter(pk=self.access_id).update(approved=False)
        self.web.force_authenticate(user=admin)
        self.assertEqual(self.online_review(pk).status_code, 409)
        with tenant_context(self.a):
            self.assertEqual(Order.objects.count(), 0)

    def test_online_wholesale_binds_approved_customer_and_staff_permission(self):
        admin = self.online_setup()
        token = self.login().data["token"]
        data = self.online_payload(price_type="wholesale")
        data["lines"][0].update(unit_price="8000.00", quantity=4, pack_size=4)
        response = self.online_submit(data, token)
        self.assertEqual(response.status_code, 201, response.content)
        pk = response.data["number"]
        with tenant_context(self.a):
            cashier = get_user_model().objects.create_user(username="online-cashier", role="CASHIER")
            account = WholesaleAccess.objects.get(pk=self.access_id).customer_id
        self.web.force_authenticate(user=cashier)
        self.assertEqual(self.online_review(pk).status_code, 403)
        self.web.force_authenticate(user=admin)
        r = self.online_review(pk)
        self.assertEqual(r.status_code, 200, r.content)
        with tenant_context(self.a):
            order = Order.objects.get()
            self.assertEqual(order.customer_id, account)
            self.assertEqual(order.order_type, "WHOLESALE")
            self.assertEqual(order.total_amount, 32000)
            self.assertEqual(Stock.objects.get(variant=self.sku).quantity_on_hand, 0)

    def test_online_wholesale_bundle_quantity_and_catalog(self):
        from .models import OnlineOrder
        self.online_setup()
        token = self.login().data["token"]
        from django.core.cache import cache
        for size in range(3, 11):
            with self.subTest(size=size):
                # Isolate each pack-size scenario from the 20/min order throttle.
                cache.clear()
                with tenant_context(self.a):
                    ProductVariant.objects.filter(pk=self.sku.pk).update(online_wholesale_pack_size=size)
                    Stock.objects.filter(variant=self.sku).update(quantity_on_hand=20)
                details = self.get(f"products/{self.product.pk}/", token).data["product"]
                variant = next(v for v in details["variants"] if v["id"] == self.sku.pk)
                self.assertEqual(variant["pack_size"], size)
                self.assertTrue(variant["in_stock"])
                for quantity, declared_size in [(1, size), (size+1, size), (size, None), (size, 4 if size != 4 else 5)]:
                    row = {"variant": self.sku.pk, "quantity": quantity, "unit_price": "8000.00"}
                    if declared_size is not None:
                        row["pack_size"] = declared_size
                    r = self.online_submit(self.online_payload(price_type="wholesale", lines=[row]), token)
                    self.assertEqual(r.status_code, 409, r.content)
                    self.assertIn("bundle", r.data)
                payload = self.online_payload(price_type="wholesale", lines=[
                    {"variant": self.sku.pk, "quantity": size*2, "unit_price": "8000.00", "pack_size": size}
                ])
                r = self.online_submit(payload, token)
                self.assertEqual(r.status_code, 201, r.content)
                with tenant_context(self.a):
                    order = OnlineOrder.objects.get(pk=r.data["number"])
                    self.assertEqual(order.total, size*2*8000)
                    self.assertEqual(order.lines[0]["quantity"], size*2)
                    self.assertEqual(order.lines[0]["pack_size"], size)
                    self.assertEqual(Stock.objects.get(variant=self.sku).quantity_on_hand, 20)
                    self.assertEqual(Order.objects.count(), 0)

    def test_online_wholesale_unconfigured_and_not_enough_for_bundle(self):
        self.online_setup()
        token = self.login().data["token"]
        for size in (0, 6):
            with tenant_context(self.a):
                ProductVariant.objects.filter(pk=self.sku.pk).update(online_wholesale_pack_size=size)
            details = self.get(f"products/{self.product.pk}/", token).data["product"]
            variant = next(v for v in details["variants"] if v["id"] == self.sku.pk)
            self.assertFalse(variant["in_stock"])
            r = self.online_submit(self.online_payload(price_type="wholesale", lines=[
                {"variant": self.sku.pk, "quantity": 6, "unit_price": "8000.00", "pack_size": 6}
            ]), token)
            self.assertEqual(r.status_code, 409, r.content)
        # Public retail is unchanged and still allows one pair.
        r = self.online_submit(self.online_payload(lines=[
            {"variant": self.sku.pk, "quantity": 1, "unit_price": "10000.00"}
        ]))
        self.assertEqual(r.status_code, 201, r.content)

    def test_online_wholesale_pack_change_does_not_break_retry_or_mutate_stock(self):
        from .models import OnlineOrder
        admin = self.online_setup()
        token = self.login().data["token"]
        payload = self.online_payload(price_type="wholesale", lines=[
            {"variant": self.sku.pk, "quantity": 4, "unit_price": "8000.00", "pack_size": 4}
        ])
        r = self.online_submit(payload, token)
        self.assertEqual(r.status_code, 201, r.content)
        with tenant_context(self.a):
            ProductVariant.objects.filter(pk=self.sku.pk).update(online_wholesale_pack_size=5)
        self.assertEqual(self.online_submit(payload, token).data, r.data)
        self.web.force_authenticate(user=admin)
        self.assertEqual(self.online_review(r.data["number"]).status_code, 409)
        with tenant_context(self.a):
            self.assertEqual(Order.objects.count(), 0)
            self.assertEqual(OnlineOrder.objects.get(pk=r.data["number"]).status, "PENDING")
            self.assertEqual(Stock.objects.get(variant=self.sku).quantity_on_hand, 4)

    def test_existing_pending_wholesale_request_keeps_original_pair_quantity(self):
        from .models import OnlineOrder
        import uuid
        admin = self.online_setup()
        with tenant_context(self.a):
            ProductVariant.objects.filter(pk=self.sku.pk).update(online_wholesale_pack_size=0)
            order = OnlineOrder.objects.create(reference=uuid.uuid4(), fingerprint="legacy",
                price_type="wholesale", customer_name="Private customer", customer_phone="090000001",
                customer_address="Mandalay", wholesale_access_id=self.access_id, total=16000,
                lines=[{"variant": self.sku.pk, "sku": self.sku.sku, "product_name": self.product.name,
                        "quantity": 2, "unit_price": "8000.00"}])
        self.web.force_authenticate(user=admin)
        r = self.online_review(order.pk)
        self.assertEqual(r.status_code, 200, r.content)
        with tenant_context(self.a):
            self.assertEqual(Order.objects.get().total_amount, 16000)
            self.assertEqual(Stock.objects.get(variant=self.sku).quantity_on_hand, 2)

    def test_bundle_admin_bulk_action_updates_only_pack_and_requires_admin(self):
        from unittest.mock import patch
        from django.contrib import admin
        from django.core.exceptions import PermissionDenied
        from products.admin import ProductVariantAdmin
        with tenant_context(self.a):
            staff = get_user_model().objects.create_superuser(
                username="pack-admin", email="pack@example.test", password="test-only-password", role="ADMIN")
            request = RequestFactory().post("/")
            request.user = staff
            panel = ProductVariantAdmin(ProductVariant, admin.site)
            queryset = ProductVariant.objects.filter(pk=self.sku.pk)
            original = queryset.values("sku", "product_id", "cost_price", "retail_price", "wholesale_price").get()
            with patch.object(panel, "message_user"):
                panel.pack_six(request, queryset)
            self.assertEqual(queryset.get().online_wholesale_pack_size, 6)
            self.assertEqual(queryset.values(*original.keys()).get(), original)
            self.assertEqual(Stock.objects.get(variant=self.sku).quantity_on_hand, 4)
            self.assertEqual(self.unpriced.online_wholesale_pack_size, 0)
            request.user = get_user_model().objects.create_user(username="pack-cashier", is_staff=True, role="CASHIER")
            self.assertIn("online_wholesale_pack_size", panel.get_readonly_fields(request))
            with self.assertRaises(PermissionDenied):
                panel.pack_four(request, queryset)
            self.assertEqual(queryset.get().online_wholesale_pack_size, 6)

    def test_admin_variant_change_with_brandless_product(self):
        """Rendering the product select must not fail for an unrelated brandless row."""
        with tenant_context(self.a):
            brandless = Product.objects.create(name="Brandless test footwear")
            self.assertEqual(str(brandless), "Brandless test footwear")
            self.assertEqual(str(self.product), "India " + self.product.name)
            variant = ProductVariant.objects.create(
                product=brandless, sku="BRANDLESS-TEST", wholesale_price="8000", retail_price="10000",
            )
            admin_user = get_user_model().objects.create_superuser(
                username="bundle-edit-admin", email="bundle-edit@example.test",
                password="test-only-password", role="ADMIN",
            )
            self.web.force_login(admin_user)
            existing = ProductVariant.objects.get(pk=self.sku.pk)
            original = {
                "product": existing.product_id, "sku": existing.sku, "barcode": existing.barcode,
                "cost_price": str(existing.cost_price), "wholesale_price": str(existing.wholesale_price),
                "retail_price": str(existing.retail_price), "is_active": "on",
                "attribute_values": list(existing.attribute_values.values_list("pk", flat=True)),
            }
        for variant_id in (existing.pk, variant.pk):
            page = self.web.get(f"/admin/products/productvariant/{variant_id}/change/", HTTP_HOST="shop-a.test")
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, "Brandless test footwear")
            self.assertContains(page, 'name="online_wholesale_pack_size"')
        response = self.web.post(
            f"/admin/products/productvariant/{existing.pk}/change/",
            {**original, "online_wholesale_pack_size": "6", "_save": "Save"}, HTTP_HOST="shop-a.test",
        )
        self.assertEqual(response.status_code, 302)
        with tenant_context(self.a):
            existing.refresh_from_db()
            self.assertEqual(existing.online_wholesale_pack_size, 6)
            self.assertEqual(existing.product_id, original["product"])
            self.assertEqual(existing.sku, original["sku"])
            self.assertEqual(str(existing.cost_price), original["cost_price"])
            self.assertEqual(str(existing.wholesale_price), original["wholesale_price"])
            self.assertEqual(str(existing.retail_price), original["retail_price"])
            self.assertEqual(set(existing.attribute_values.values_list("pk", flat=True)), set(original["attribute_values"]))
            self.assertEqual(Stock.objects.get(variant=existing).quantity_on_hand, 4)

    def test_optional_delivery_fee_admin_approval_and_retry(self):
        from decimal import Decimal
        from .models import OnlineOrder
        admin = self.online_setup()
        data = self.online_payload(delivery_fee_requested=True)
        submitted = self.online_submit(data)
        self.assertEqual(submitted.status_code, 201, submitted.content)
        self.assertIsNone(submitted.data["delivery_fee"])
        self.assertIsNone(submitted.data["checkout_total"])
        self.assertEqual(self.online_submit(data).data, submitted.data)
        with tenant_context(self.a):
            self.assertEqual(Order.objects.count(), 0)
            self.assertEqual(Stock.objects.get(variant=self.sku).quantity_on_hand, 4)
        self.web.force_authenticate(user=admin)
        url = f"/api/shop/staff/orders/{submitted.data['number']}/review/"
        for bad in ["-1", "abc", "1.001", "99999999.99"]:
            response = self.web.post(url, {"action":"approve","delivery_fee":bad}, format="json", HTTP_HOST="shop-a.test")
            self.assertEqual(response.status_code, 400, response.content)
        result = self.web.post(url, {"action":"approve","delivery_fee":"2500.25"}, format="json", HTTP_HOST="shop-a.test")
        self.assertEqual(result.status_code, 200, result.content)
        retry = self.web.post(url, {"action":"approve","delivery_fee":"9000"}, format="json", HTTP_HOST="shop-a.test")
        self.assertEqual(retry.data["sale_id"], result.data["sale_id"])
        self.assertEqual(retry.data["delivery_fee"], "2500.25")
        with tenant_context(self.a):
            sale = Order.objects.get()
            self.assertEqual(sale.delivery_fee, Decimal("2500.25"))
            self.assertEqual(sale.total_amount, Decimal("22500.25"))
            self.assertEqual(sale.balance_due, Decimal("22500.25"))
            self.assertEqual(sale.items.get().quantity, 2)
            self.assertEqual(sale.items.get().price_at_sale, Decimal("10000"))
            self.assertEqual(OnlineOrder.objects.get().total, Decimal("20000"))
            self.assertEqual(Stock.objects.get(variant=self.sku).quantity_on_hand, 2)
        self.web.force_authenticate(user=None)
        status = self.web.post("/api/shop/order-status/", {"reference":data["reference"]}, format="json", HTTP_HOST="shop-a.test")
        self.assertEqual(status.data["checkout_total"], "22500.25")
        self.assertEqual(status.data["delivery_fee"], "2500.25")

    def test_public_cannot_choose_delivery_amount(self):
        self.online_setup()
        response = self.online_submit(self.online_payload(delivery_fee="0.00", delivery_fee_requested=True))
        self.assertEqual(response.status_code, 400)
        with tenant_context(self.a):
            from .models import OnlineOrder
            self.assertEqual(OnlineOrder.objects.count(), 0)

    def test_optional_delivery_fee_waived_and_wholesale(self):
        admin = self.online_setup()
        token = self.login().data["token"]
        data = self.online_payload(price_type="wholesale", delivery_fee_requested=False)
        data["lines"][0].update(unit_price="8000.00", quantity=4, pack_size=4)
        submitted = self.online_submit(data, token)
        self.assertEqual(submitted.status_code, 201, submitted.content)
        self.web.force_authenticate(user=admin)
        result = self.online_review(submitted.data["number"])
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.data["delivery_fee"], "0.00")
        self.assertEqual(result.data["checkout_total"], "32000.00")
        with tenant_context(self.a):
            self.assertEqual(Order.objects.get().total_amount, 32000)

    def test_pos_delivery_fee_permissions_and_payment(self):
        from decimal import Decimal
        from types import SimpleNamespace
        from rest_framework.exceptions import PermissionDenied
        from sales.serializers import OrderSerializer
        from sales.models import OrderPayment
        admin = self.online_setup()
        with tenant_context(self.a):
            cashier = get_user_model().objects.create_user(username="fee-cashier", role="CASHIER")
            data = {"items":[{"variant":self.sku.pk,"quantity":2}], "order_type":"RETAIL",
                    "delivery_fee":"2500.25", "amount_paid":"21000.00",
                    "customer_name":"Fee buyer","customer_phone":"09123456789"}
            serializer = OrderSerializer(data=data, context={"request":SimpleNamespace(user=cashier)})
            self.assertTrue(serializer.is_valid(), serializer.errors)
            with self.assertRaises(PermissionDenied):
                serializer.save(cashier="cashier")
            self.assertEqual(Order.objects.count(), 0)
            serializer = OrderSerializer(data=data, context={"request":SimpleNamespace(user=admin)})
            self.assertTrue(serializer.is_valid(), serializer.errors)
            sale = serializer.save(cashier="admin")
            self.assertEqual(sale.total_amount, Decimal("22500.25"))
            self.assertEqual(sale.balance_due, Decimal("1500.25"))
            self.assertEqual(OrderPayment.objects.get(order=sale).amount, Decimal("21000.00"))

    def test_delivery_fee_held_cart_snapshot(self):
        from types import SimpleNamespace
        from rest_framework.exceptions import PermissionDenied
        from sales.order_actions import DraftInput, snapshot
        admin = self.online_setup()
        with tenant_context(self.a):
            form = DraftInput(data={"items":[{"variant":self.sku.pk,"quantity":2,"price_at_sale":"10000.00"}],
                                    "order_type":"RETAIL","delivery_fee":"1500.50"})
            self.assertTrue(form.is_valid(), form.errors)
            held = snapshot(form.validated_data, SimpleNamespace(user=admin))
            self.assertEqual(held["delivery_fee"], "1500.50")
            cashier = get_user_model().objects.create_user(username="draft-cashier", role="CASHIER")
            with self.assertRaises(PermissionDenied):
                snapshot(form.validated_data, SimpleNamespace(user=cashier))
            self.assertEqual(Order.objects.count(), 0)
            self.assertEqual(Stock.objects.get(variant=self.sku).quantity_on_hand, 4)
