import uuid
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('products', '0010_product_photo'),
        ('sales', '0015_orderitem_product_name_snapshot'),
    ]
    operations = [
        migrations.CreateModel(
            name='ProductNameUpdateBatch',
            fields=[
                ('id', models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False, serialize=False)),
                ('status', models.CharField(max_length=10, choices=[('REVIEW', 'Awaiting approval'), ('APPLIED', 'Names updated'), ('CANCELLED', 'Cancelled')], default='REVIEW', db_index=True)),
                ('rows', models.JSONField(default=list)),
                ('source_row_count', models.PositiveIntegerField(default=0)),
                ('review_version', models.CharField(max_length=64)),
                ('source_name', models.CharField(max_length=255)),
                ('submitted_by', models.CharField(max_length=255)),
                ('submitted_by_id', models.CharField(max_length=64)),
                ('submitted_at', models.DateTimeField(auto_now_add=True)),
                ('resolved_by', models.CharField(max_length=255, blank=True)),
                ('resolved_by_id', models.CharField(max_length=64, blank=True)),
                ('resolved_at', models.DateTimeField(null=True, blank=True)),
            ],
            options={'ordering': ['-submitted_at', '-id']},
        ),
    ]
