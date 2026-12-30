from decimal import Decimal
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("sales", "0016_opening_balance")]
    operations = [
        migrations.AddField(model_name="order", name="delivery_fee",
            field=models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))),
        migrations.AddConstraint(model_name="order",
            constraint=models.CheckConstraint(check=models.Q(delivery_fee__gte=0, delivery_fee__lte=models.F("total_amount")), name="sales_order_delivery_fee_valid")),
    ]
