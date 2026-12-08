from decimal import Decimal
from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies=[('sales','0011_print_vouchers')]
    operations=[
        migrations.AddField(model_name='order',name='return_allowance',field=models.DecimalField(max_digits=10,decimal_places=2,default=Decimal('0.00'))),
        migrations.AddField(model_name='order',name='refund_paid',field=models.DecimalField(max_digits=10,decimal_places=2,default=Decimal('0.00'))),
        migrations.AddConstraint(model_name='order',constraint=models.CheckConstraint(check=models.Q(return_allowance__gte=0, refund_paid__gte=0) & models.Q(return_allowance__lte=models.F('total_amount'), refund_paid__lte=models.F('amount_paid')) & models.Q(amount_paid__lte=models.F('total_amount')-models.F('return_allowance')+models.F('refund_paid')),name='sales_order_return_limits')),
        migrations.CreateModel(name='CustomerReturnSettlement',fields=[
            ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
            ('customer_return',models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,related_name='financial_settlement',to='sales.customerreturn')),
            ('request_id',models.UUIDField(unique=True)),('allowance',models.DecimalField(max_digits=10,decimal_places=2)),
            ('debt_reduction',models.DecimalField(max_digits=10,decimal_places=2)),('refund_amount',models.DecimalField(max_digits=10,decimal_places=2)),
            ('refund_method',models.CharField(max_length=50,blank=True)),('notes',models.TextField()),('approved_by',models.CharField(max_length=255)),('created_at',models.DateTimeField(auto_now_add=True))],options={'ordering':['-id']}),
        migrations.AddConstraint(model_name='customerreturnsettlement',constraint=models.CheckConstraint(check=models.Q(allowance__gt=0,debt_reduction__gte=0,refund_amount__gte=0)&models.Q(allowance=models.F('debt_reduction')+models.F('refund_amount')),name='sales_return_settlement_balanced')),
    ]
