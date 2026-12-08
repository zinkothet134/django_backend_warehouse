from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies = [("sales", "0010_product_exchanges")]
    operations = [
        migrations.AlterField(model_name="receiptprintjob", name="order", field=models.ForeignKey(to="sales.order", on_delete=django.db.models.deletion.PROTECT, null=True, blank=True)),
        migrations.AddField(model_name="receiptprintjob", name="document_kind", field=models.CharField(max_length=20, default="SALE", db_index=True)),
    ]
