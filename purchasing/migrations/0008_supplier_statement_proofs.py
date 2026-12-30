from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("purchasing", "0007_supplier_opening_balance")]
    operations = [
        migrations.AlterField(model_name="supplierpayment", name="method",
            field=models.CharField(choices=[("CASH","Cash"),("BANK","Bank transfer"),("KPAY","KPay"),
                ("AYA_PAY","AYA Pay"),("CARD","Card"),("OTHER","Other")], default="CASH", max_length=12)),
        migrations.CreateModel(name="SupplierPaymentProof", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("image_jpeg", models.BinaryField(editable=False)),
            ("digest", models.CharField(editable=False, max_length=64)),
            ("recorded_by", models.CharField(editable=False, max_length=255)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("payment", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="transfer_proof", to="purchasing.supplierpayment")),
            ("opening_payment", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="transfer_proof", to="purchasing.supplieropeningbalanceentry")),
        ]),
        migrations.AddConstraint(model_name="supplierpaymentproof",
            constraint=models.CheckConstraint(check=(
                models.Q(payment__isnull=False, opening_payment__isnull=True) |
                models.Q(payment__isnull=True, opening_payment__isnull=False)
            ), name="supplier_proof_one_payment")),
    ]
