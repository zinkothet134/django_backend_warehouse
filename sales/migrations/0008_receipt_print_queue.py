from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies = [("sales", "0007_order_credit_and_payments")]
    operations = [
        migrations.CreateModel(name="ReceiptPrinter", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("name", models.CharField(max_length=80, unique=True)),
            ("token_hash", models.CharField(editable=False, max_length=64, unique=True)),
            ("enabled", models.BooleanField(default=True)),
        ]),
        migrations.CreateModel(name="ReceiptPrintJob", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("request_id", models.UUIDField(unique=True)),
            ("payload", models.JSONField()),
            ("state", models.CharField(db_index=True, default="PENDING", max_length=12)),
            ("detail", models.CharField(blank=True, default="", max_length=250)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("claimed_at", models.DateTimeField(blank=True, null=True)),
            ("order", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="sales.order")),
            ("printer", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="sales.receiptprinter")),
        ]),
    ]
