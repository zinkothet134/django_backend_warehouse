from decimal import Decimal
from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [('sales','0012_customer_return_settlements')]
    operations = [
        migrations.AddField(model_name='productexchange',name='debt_reduction',field=models.DecimalField(max_digits=10,decimal_places=2,default=Decimal('0.00'))),
        migrations.AddField(model_name='productexchange',name='refund_amount',field=models.DecimalField(max_digits=10,decimal_places=2,default=Decimal('0.00'))),
        migrations.AddField(model_name='productexchange',name='refund_method',field=models.CharField(max_length=50,blank=True,default='')),
        migrations.RemoveConstraint(model_name='productexchange',name='sales_exchange_balanced'),
        migrations.AddConstraint(model_name='productexchange',constraint=models.CheckConstraint(check=models.Q(returned_value__gte=0,replacement_value__gte=0,additional_paid__gte=0,debt_reduction__gte=0,refund_amount__gte=0)&models.Q(replacement_value=models.F('returned_value')+models.F('additional_paid')-models.F('debt_reduction')-models.F('refund_amount'))&(models.Q(additional_paid=0)|models.Q(debt_reduction=0,refund_amount=0)),name='sales_exchange_balanced_v2')),
    ]
