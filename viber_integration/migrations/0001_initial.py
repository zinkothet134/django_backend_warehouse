import uuid
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True
    dependencies = [('products', '0008_attribute_alter_productvariant_unique_together_and_more')]
    operations = [
        migrations.CreateModel(
            name='ViberConnection',
            fields=[
                ('id', models.PositiveSmallIntegerField(default=1, editable=False, primary_key=True, serialize=False)),
                ('channel_id', models.CharField(max_length=255)),
                ('channel_name', models.CharField(max_length=255)),
                ('sender_id', models.CharField(max_length=255)),
                ('fingerprint', models.CharField(editable=False, max_length=64)),
                ('connected_at', models.DateTimeField(auto_now=True)),
            ],
        ),
        migrations.CreateModel(
            name='ViberPost',
            fields=[
                ('id', models.UUIDField(editable=False, primary_key=True, serialize=False)),
                ('media_id', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('product_name', models.CharField(max_length=255)),
                ('product_code', models.CharField(max_length=60)),
                ('variants', models.JSONField(default=list)),
                ('bundle_size', models.PositiveIntegerField(default=1)),
                ('caption', models.CharField(max_length=768)),
                ('image_jpeg', models.BinaryField(editable=False)),
                ('request_hash', models.CharField(editable=False, max_length=64)),
                ('channel_name', models.CharField(max_length=255)),
                ('channel_id', models.CharField(max_length=255)),
                ('state', models.CharField(choices=[('PENDING','Submitting'),('SENT','Accepted by Viber'),('FAILED','Rejected by Viber'),('UNKNOWN','Outcome uncertain')], default='PENDING', max_length=12)),
                ('detail', models.CharField(blank=True, default='', max_length=255)),
                ('message_token', models.CharField(blank=True, default='', max_length=100)),
                ('created_by', models.CharField(max_length=255)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('product', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, to='products.product')),
            ],
            options={'ordering': ['-created_at','-id']},
        ),
    ]
