from django.db import migrations, models
import django.db.models.deletion
import uuid


class Migration(migrations.Migration):
    dependencies = [("sales", "0015_orderitem_product_name_snapshot")]

    operations = [
        migrations.CreateModel(
            name="OpeningBalanceEntry",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(max_length=12, choices=[("OPENING", "Opening balance"), ("CORRECTION", "Balance correction"), ("PAYMENT", "Payment received")])),
                ("delta", models.DecimalField(max_digits=12, decimal_places=2)),
                ("before", models.DecimalField(max_digits=12, decimal_places=2)),
                ("after", models.DecimalField(max_digits=12, decimal_places=2)),
                ("as_of", models.DateField(help_text="Paper balance date or payment date")),
                ("notes", models.TextField()),
                ("actor", models.CharField(max_length=255)),
                ("payment_method", models.CharField(max_length=50, blank=True, default="")),
                ("reference", models.UUIDField(default=uuid.uuid4, unique=True, editable=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("customer", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="opening_balance_entries", to="sales.customer")),
                ("checkout_order", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, null=True, blank=True, related_name="opening_balance_payments", to="sales.order")),
            ],
            options={"ordering": ["-id"], "verbose_name": "Opening balance entry", "verbose_name_plural": "Opening balance history"},
        ),
        migrations.AddConstraint(
            model_name="openingbalanceentry",
            constraint=models.CheckConstraint(check=models.Q(before__gte=0, after__gte=0) & models.Q(after=models.F("before") + models.F("delta")) & ~models.Q(delta=0), name="sales_opening_balance_math"),
        ),
        migrations.AddConstraint(
            model_name="openingbalanceentry",
            constraint=models.CheckConstraint(check=(models.Q(kind="PAYMENT", delta__lt=0) & ~models.Q(payment_method="")) | models.Q(kind__in=["OPENING", "CORRECTION"], payment_method="", checkout_order__isnull=True), name="sales_opening_entry_kind"),
        ),
    ]
