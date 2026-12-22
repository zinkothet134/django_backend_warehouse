import uuid
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('inventory', '0001_initial')]
    operations = [
        migrations.CreateModel(name='StockImportBatch', fields=[
            ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
            ('reference', models.CharField(max_length=80, unique=True)),
            ('mode', models.CharField(choices=[('RECEIVE','Receive stock'),('COUNT','Physical stock count')], max_length=10)),
            ('status', models.CharField(choices=[('APPROVED','Approved product list'),('STAGED','Uploaded preview'),('POSTED','Posted to inventory'),('CANCELLED','Cancelled')], db_index=True, default='APPROVED', max_length=12)),
            ('location', models.JSONField(default=dict)),
            ('approved_rows', models.JSONField(default=list)),
            ('approval_version', models.CharField(max_length=64)),
            ('approved_by', models.CharField(max_length=255)),
            ('approved_at', models.DateTimeField(auto_now_add=True)),
            ('preview_rows', models.JSONField(default=list)),
            ('preview_version', models.UUIDField(blank=True, null=True)),
            ('upload_sha256', models.CharField(blank=True, max_length=64)),
            ('upload_name', models.CharField(blank=True, max_length=255)),
            ('uploaded_by', models.CharField(blank=True, max_length=255)),
            ('uploaded_by_id', models.CharField(blank=True, max_length=64)),
            ('uploaded_at', models.DateTimeField(blank=True, null=True)),
            ('posted_by', models.CharField(blank=True, max_length=255)),
            ('posted_at', models.DateTimeField(blank=True, null=True)),
            ('updated_at', models.DateTimeField(auto_now=True)),
        ], options={'ordering':['-updated_at']}),
        migrations.CreateModel(name='StockImportEvent', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('action', models.CharField(max_length=20)),
            ('actor', models.CharField(max_length=255)),
            ('actor_id', models.CharField(max_length=64)),
            ('details', models.JSONField(default=dict)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('batch', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='events', to='inventory.stockimportbatch')),
        ], options={'ordering':['id']}),
    ]
