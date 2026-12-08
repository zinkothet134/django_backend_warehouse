from django.db import migrations, models
import django.db.models.deletion as deletion


class Migration(migrations.Migration):
    dependencies = [("sales", "0008_receipt_print_queue"), ("purchasing", "0003_supplier_return_dispatch")]
    operations = [
        migrations.CreateModel(name="CustomerReturn", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("request_id", models.UUIDField(unique=True)),
            ("quantity", models.PositiveIntegerField()),
            ("reason", models.CharField(max_length=20)),
            ("disposition", models.CharField(max_length=20)),
            ("notes", models.TextField(blank=True)),
            ("received_by", models.CharField(max_length=255)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("dispatched_at", models.DateTimeField(null=True, blank=True)),
            ("dispatched_by", models.CharField(max_length=255, blank=True)),
            ("dispatch_notes", models.TextField(blank=True)),
            ("order_item", models.ForeignKey(on_delete=deletion.PROTECT, related_name="customer_returns", to="sales.orderitem")),
            ("location", models.ForeignKey(null=True, blank=True, on_delete=deletion.PROTECT, to="inventory.warehouselocation")),
            ("supplier_item", models.ForeignKey(null=True, blank=True, on_delete=deletion.PROTECT, related_name="customer_return_dispatches", to="purchasing.purchaseorderitem")),
        ], options={"ordering": ["-id"]}),
        migrations.AddConstraint(model_name="customerreturn", constraint=models.CheckConstraint(check=models.Q(quantity__gt=0), name="sales_customer_return_positive_qty")),
    ]
