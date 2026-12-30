from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("storefront", "0002_online_order"), ("sales", "0017_order_delivery_fee")]
    operations = [
        migrations.AddField(model_name="onlineorder", name="delivery_fee_requested",
            field=models.BooleanField(null=True, default=None, blank=True)),
        migrations.AddField(model_name="onlineorder", name="delivery_fee",
            field=models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)),
    ]
