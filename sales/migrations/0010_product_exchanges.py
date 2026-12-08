from django.db import migrations, models
import django.db.models.deletion as deletion


class Migration(migrations.Migration):
    dependencies = [("sales", "0009_customer_returns")]
    operations = [
        migrations.CreateModel(name="ProductExchange", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("request_id", models.UUIDField(unique=True)),
            ("request_hash", models.CharField(max_length=64)),
            ("returned_value", models.DecimalField(max_digits=14, decimal_places=2)),
            ("replacement_value", models.DecimalField(max_digits=14, decimal_places=2)),
            ("additional_paid", models.DecimalField(max_digits=14, decimal_places=2)),
            ("payment_method", models.CharField(max_length=50, blank=True)),
            ("notes", models.TextField(blank=True)),
            ("completed_by", models.CharField(max_length=255)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("order", models.ForeignKey(on_delete=deletion.PROTECT, related_name="product_exchanges", to="sales.order")),
        ], options={"ordering": ["-id"]}),
        migrations.AddConstraint(model_name="productexchange", constraint=models.CheckConstraint(check=models.Q(returned_value__gte=0, additional_paid__gte=0) & models.Q(replacement_value=models.F("returned_value") + models.F("additional_paid")), name="sales_exchange_balanced")),
        migrations.CreateModel(name="ProductExchangeLine", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("replacement_name", models.CharField(max_length=255)),
            ("replacement_sku", models.CharField(max_length=50)),
            ("quantity", models.PositiveIntegerField()),
            ("original_unit_price", models.DecimalField(max_digits=10, decimal_places=2)),
            ("replacement_unit_price", models.DecimalField(max_digits=10, decimal_places=2)),
            ("replacement_unit_cost", models.DecimalField(max_digits=10, decimal_places=2)),
            ("exchange", models.ForeignKey(on_delete=deletion.PROTECT, related_name="lines", to="sales.productexchange")),
            ("customer_return", models.OneToOneField(on_delete=deletion.PROTECT, related_name="exchange_line", to="sales.customerreturn")),
            ("replacement_variant", models.ForeignKey(on_delete=deletion.PROTECT, to="products.productvariant")),
            ("location", models.ForeignKey(on_delete=deletion.PROTECT, to="inventory.warehouselocation")),
        ]),
        migrations.AddConstraint(model_name="productexchangeline", constraint=models.CheckConstraint(check=models.Q(quantity__gt=0, original_unit_price__gt=0, replacement_unit_price__gt=0, replacement_unit_cost__gte=0), name="sales_exchange_line_valid")),
    ]
