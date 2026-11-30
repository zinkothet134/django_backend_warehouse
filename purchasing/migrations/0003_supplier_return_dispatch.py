"""Physical supplier-return dispatches; supplier financial settlement is separate."""

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("inventory", "0001_initial"),
        ("purchasing", "0002_supplier_payments_return_requests"),
    ]

    operations = [
        migrations.AlterField(
            model_name="supplierreturnrequest",
            name="status",
            field=models.CharField(
                max_length=12,
                choices=[
                    ("REQUESTED", "Requested"),
                    ("RETURNED", "Dispatched to supplier"),
                    ("CANCELLED", "Cancelled"),
                ],
                default="REQUESTED",
            ),
        ),
        migrations.CreateModel(
            name="SupplierReturnDispatch",
            fields=[
                ("id", models.BigAutoField(
                    auto_created=True, primary_key=True, serialize=False,
                    verbose_name="ID"
                )),
                ("quantity", models.PositiveIntegerField(
                    validators=[MinValueValidator(1)]
                )),
                ("notes", models.TextField(blank=True)),
                ("processed_at", models.DateTimeField(auto_now_add=True)),
                ("processed_by", models.ForeignKey(
                    to=settings.AUTH_USER_MODEL, null=True, blank=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name="supplier_returns_dispatched",
                )),
                ("return_request", models.OneToOneField(
                    to="purchasing.supplierreturnrequest",
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="dispatch",
                )),
                ("stock", models.ForeignKey(
                    to="inventory.stock",
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="supplier_return_dispatches",
                )),
            ],
            options={"ordering": ["-processed_at", "-pk"]},
        ),
    ]
