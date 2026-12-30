from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("purchasing", "0008_supplier_statement_proofs")]
    operations = [
        migrations.CreateModel(name="SupplierPaymentBatch", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("request_id", models.UUIDField(editable=False, unique=True)),
            ("payload_digest", models.CharField(editable=False, max_length=64)),
            ("total_amount", models.DecimalField(max_digits=18, decimal_places=2)),
            ("method", models.CharField(choices=[("CASH","Cash"),("BANK","Bank transfer"),("KPAY","KPay"),("AYA_PAY","AYA Pay"),("CARD","Card"),("OTHER","Other")], max_length=12)),
            ("paid_on", models.DateField()),
            ("external_reference", models.CharField(blank=True, max_length=100)),
            ("notes", models.TextField(blank=True)),
            ("recorded_by", models.CharField(editable=False, max_length=255)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("image_jpeg", models.BinaryField(editable=False, null=True)),
            ("image_digest", models.CharField(blank=True, editable=False, max_length=64)),
            ("proof_recorded_by", models.CharField(blank=True, editable=False, max_length=255)),
            ("proof_recorded_at", models.DateTimeField(editable=False, null=True)),
            ("supplier", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="payment_batches", to="purchasing.supplier")),
        ], options={"ordering": ["-created_at", "-pk"]}),
        migrations.AddConstraint(model_name="supplierpaymentbatch", constraint=models.CheckConstraint(check=models.Q(total_amount__gt=0), name="supplier_batch_positive_total")),
        migrations.AddConstraint(model_name="supplierpaymentbatch", constraint=models.UniqueConstraint(fields=["supplier","method","external_reference"], condition=~models.Q(external_reference=""), name="supplier_batch_unique_transfer_ref")),
        migrations.AddField(model_name="supplierpayment", name="batch", field=models.ForeignKey(blank=True, editable=False, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="po_payments", to="purchasing.supplierpaymentbatch")),
        migrations.AddField(model_name="supplieropeningbalanceentry", name="batch", field=models.ForeignKey(blank=True, editable=False, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="opening_payments", to="purchasing.supplierpaymentbatch")),
    ]
