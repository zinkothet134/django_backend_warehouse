# Adds tenant-local supplier payment tracking and non-posting return requests.
# Existing purchase orders remain UNVERIFIED until explicitly reconciled.
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("purchasing", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="purchaseorder",
            name="payment_due_date",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="purchaseorder",
            name="payment_tracking_verified",
            field=models.BooleanField(default=False, editable=False),
        ),
        migrations.AlterField(
            model_name="purchaseorder",
            name="supplier",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="purchase_orders",
                to="purchasing.supplier",
            ),
        ),
        migrations.AlterField(
            model_name="purchaseorderitem",
            name="quantity",
            field=models.PositiveIntegerField(
                validators=[MinValueValidator(1)]
            ),
        ),
        migrations.AlterField(
            model_name="purchaseorderitem",
            name="unit_cost",
            field=models.DecimalField(
                max_digits=10, decimal_places=2,
                validators=[MinValueValidator(Decimal("0.00"))],
            ),
        ),
        migrations.CreateModel(
            name="SupplierPayment",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("amount", models.DecimalField(
                    decimal_places=2, max_digits=14,
                    validators=[MinValueValidator(Decimal("0.01"))],
                )),
                ("method", models.CharField(
                    max_length=12, default="CASH", choices=[
                        ("CASH", "Cash"), ("BANK", "Bank transfer"),
                        ("CARD", "Card"), ("OTHER", "Other"),
                    ],
                )),
                ("paid_on", models.DateField(default=django.utils.timezone.localdate)),
                ("reference", models.CharField(max_length=100)),
                ("notes", models.TextField(blank=True)),
                ("is_opening_record", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("purchase_order", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="payments", to="purchasing.purchaseorder",
                )),
                ("recorded_by", models.ForeignKey(
                    blank=True, null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name="supplier_payments_recorded",
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={"ordering": ["-created_at", "-pk"]},
        ),
        migrations.CreateModel(
            name="SupplierReturnRequest",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("quantity", models.PositiveIntegerField(validators=[MinValueValidator(1)])),
                ("reason", models.CharField(
                    max_length=20, choices=[
                        ("DAMAGED", "Damaged or defective"),
                        ("WRONG_SIZE", "Wrong size"),
                        ("WRONG_PRODUCT", "Wrong product"),
                        ("OTHER", "Other"),
                    ],
                )),
                ("notes", models.TextField(blank=True)),
                ("status", models.CharField(
                    max_length=12, default="REQUESTED",
                    choices=[("REQUESTED", "Requested"), ("CANCELLED", "Cancelled")],
                )),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("purchase_order", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="return_requests", to="purchasing.purchaseorder",
                )),
                ("purchase_order_item", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="return_requests", to="purchasing.purchaseorderitem",
                )),
                ("requested_by", models.ForeignKey(
                    blank=True, null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name="supplier_returns_requested",
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={"ordering": ["-created_at", "-pk"]},
        ),
        migrations.AddConstraint(
            model_name="supplierpayment",
            constraint=models.UniqueConstraint(
                fields=("purchase_order", "reference"),
                name="uniq_supplier_payment_reference_per_po",
            ),
        ),
    ]
