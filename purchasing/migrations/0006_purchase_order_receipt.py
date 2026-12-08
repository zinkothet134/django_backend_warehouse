from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('purchasing', '0005_supplier_claim_settlements'), ('inventory', '__first__')]
    operations = [
        migrations.CreateModel(
            name='PurchaseOrderReceipt',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('mode', models.CharField(choices=[('ADD_STOCK', 'Add newly received stock'), ('ALREADY_STOCKED', 'Already recorded in inventory')], max_length=20)),
                ('items_snapshot', models.JSONField(default=list)),
                ('notes', models.TextField(blank=True)),
                ('recorded_by', models.CharField(max_length=255)),
                ('received_at', models.DateTimeField(auto_now_add=True)),
                ('location', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='inventory.warehouselocation')),
                ('purchase_order', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='receipt_record', to='purchasing.purchaseorder')),
            ],
        ),
    ]
