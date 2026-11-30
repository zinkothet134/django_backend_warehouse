from decimal import Decimal
from django.db import migrations, models
import django.db.models.deletion


def mark_legacy_orders_unverified(apps, schema_editor):
    # Existing completed orders never tracked cash received, so it is unsafe to
    # assume they were all paid or all unpaid. Reconciliation is a separate step.
    Order = apps.get_model("sales", "Order")
    Order.objects.using(schema_editor.connection.alias).all().update(
        payment_status="UNVERIFIED"
    )


class Migration(migrations.Migration):
    dependencies = [
        ("sales", "0006_orderitem_cost_at_sale"),
    ]

    operations = [
        migrations.AddField(
            model_name="order",
            name="amount_paid",
            field=models.DecimalField(
                decimal_places=2, default=Decimal("0.00"), max_digits=10,
            ),
        ),
        migrations.AddField(
            model_name="order",
            name="payment_status",
            field=models.CharField(
                max_length=12, default="UNPAID", db_index=True,
                choices=[
                    ("UNVERIFIED", "Unverified legacy payment"),
                    ("UNPAID", "Unpaid"),
                    ("PARTIAL", "Partially paid"),
                    ("PAID", "Paid"),
                ],
            ),
        ),
        migrations.AddField(
            model_name="order",
            name="payment_due_date",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="order",
            name="payment_notes",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AlterModelOptions(
            name="orderitem",
            options={
                "permissions": [
                    ("override_unit_price", "Can override the standard POS unit price")
                ]
            },
        ),
        migrations.CreateModel(
            name="OrderPayment",
            fields=[
                ("id", models.BigAutoField(
                    auto_created=True, primary_key=True,
                    serialize=False, verbose_name="ID",
                )),
                ("amount", models.DecimalField(decimal_places=2, max_digits=10)),
                ("payment_method", models.CharField(default="CASH", max_length=50)),
                ("notes", models.TextField(blank=True, default="")),
                ("received_by", models.CharField(blank=True, default="", max_length=255)),
                ("source", models.CharField(
                    max_length=12, choices=[
                        ("CHECKOUT", "Initial checkout payment"),
                        ("FOLLOWUP", "Later collection"),
                    ],
                )),
                ("client_reference", models.UUIDField(blank=True, null=True, unique=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("order", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="payments", to="sales.order",
                )),
            ],
            options={"ordering": ["-created_at", "-id"]},
        ),
        migrations.AddConstraint(
            model_name="order",
            constraint=models.CheckConstraint(
                check=models.Q(amount_paid__gte=0) & models.Q(amount_paid__lte=models.F("total_amount")),
                name="sales_order_paid_within_total",
            ),
        ),
        migrations.AddConstraint(
            model_name="orderpayment",
            constraint=models.CheckConstraint(
                check=models.Q(amount__gt=0),
                name="sales_orderpayment_amount_positive",
            ),
        ),
        migrations.RunPython(mark_legacy_orders_unverified, migrations.RunPython.noop),
    ]
