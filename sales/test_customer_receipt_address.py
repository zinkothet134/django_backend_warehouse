from django.db import connection
from django.test import TransactionTestCase
from django_tenants.utils import tenant_context

from customers.models import Client
from products.models import Brand, Product, ProductVariant
from inventory.models import WarehouseLocation, Stock
from sales.models import Customer, Order
from sales.serializers import OrderSerializer
from sales.printing import snapshot


class CustomerReceiptAddressTests(TransactionTestCase):

    def test_customer_addresses(self):
        cfg = connection.settings_dict

        self.assertIn(
            cfg.get("HOST"),
            ("localhost", "127.0.0.1", "::1", "")
        )
        self.assertEqual(
            cfg.get("NAME"),
            "test_footwear_pos_dev"
        )

        connection.set_schema_to_public()

        tenant = Client.objects.create(
            schema_name="receipt_address_test",
            name="Synthetic Address Test"
        )

        with tenant_context(tenant):
            brand = Brand.objects.create(name="Test Brand")

            product = Product.objects.create(
                name="Test Product",
                brand=brand
            )

            variant = ProductVariant.objects.create(
                product=product,
                sku="ADDRESS-TEST-001",
                retail_price="1000",
                wholesale_price="800"
            )

            location = WarehouseLocation.objects.create(
                name="Test Warehouse"
            )

            Stock.objects.create(
                variant=variant,
                location=location,
                quantity_on_hand=100
            )

            cases = [
                ("New customer", False, None, "Address A", "Address A", False),
                ("Existing empty", True, None, "Address B", "Address B", False),
                ("Preserve existing", True, "Original", "New", "Original", False),
                ("Blank input", True, None, "", "", False),
                ("Selected customer", True, "", "Address C", "Address C", True),
            ]

            for index, case in enumerate(cases, 1):
                title, exists, old, supplied, expected, selected = case

                with self.subTest(case=title):
                    name = f"Test Customer {index}"
                    phone = f"090000000{index:02d}"
                    customer = None

                    if exists:
                        customer = Customer.objects.create(
                            name=name,
                            phone=phone,
                            address=old
                        )

                    data = {
                        "customer_name": name,
                        "customer_phone": phone,
                        "customer_address": supplied,
                        "order_type": "RETAIL",
                        "payment_method": "CASH",
                        "items": [
                            {
                                "variant": variant.pk,
                                "quantity": 1
                            }
                        ]
                    }

                    if selected:
                        data["customer"] = customer.pk

                    serializer = OrderSerializer(data=data)
                    serializer.is_valid(raise_exception=True)
                    order = serializer.save(cashier="Test")

                    order = Order.objects.select_related(
                        "customer"
                    ).get(pk=order.pk)

                    self.assertEqual(
                        order.customer.address or "",
                        expected
                    )

                    payload = snapshot(
                        order,
                        include_customer_balance=False
                    )

                    self.assertEqual(
                        payload["customer_address"],
                        expected
                    )

                    print("PASS:", title)
