from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("purchasing", "0006_purchase_order_receipt")]
    operations = [
        migrations.CreateModel(
            name="SupplierOpeningBalanceEntry",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(max_length=12, choices=[("OPENING", "Opening payable"), ("CORRECTION", "Correction"), ("PAYMENT", "Actual payment to supplier")])),
                ("before", models.DecimalField(max_digits=12, decimal_places=2)),
                ("delta", models.DecimalField(max_digits=12, decimal_places=2)),
                ("after", models.DecimalField(max_digits=12, decimal_places=2)),
                ("as_of", models.DateField()),
                ("notes", models.TextField()),
                ("actor", models.CharField(max_length=255)),
                ("reference", models.UUIDField(unique=True, editable=False)),
                ("payment_method", models.CharField(max_length=12, blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("supplier", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="opening_entries", to="purchasing.supplier")),
            ],
            options={"ordering": ["-id"]},
        ),
        migrations.AddConstraint(model_name="supplieropeningbalanceentry", constraint=models.CheckConstraint(check=models.Q(before__gte=0, after__gte=0, after=models.F("before")+models.F("delta")) & ~models.Q(delta=0), name="supplier_opening_valid_delta")),
        migrations.AddConstraint(model_name="supplieropeningbalanceentry", constraint=models.CheckConstraint(check=(models.Q(kind="PAYMENT", delta__lt=0, payment_method__in=["CASH", "BANK", "KPAY", "AYA_PAY", "CARD", "OTHER"]) | models.Q(kind__in=["OPENING", "CORRECTION"], payment_method="")), name="supplier_opening_valid_kind")),
    ]
