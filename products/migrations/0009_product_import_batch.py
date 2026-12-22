import uuid
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('products', '0008_attribute_alter_productvariant_unique_together_and_more')]
    operations = [
        migrations.CreateModel(
            name='ProductImportBatch',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('reference', models.CharField(max_length=80, unique=True)),
                ('status', models.CharField(choices=[('REVIEW', 'Awaiting admin review'), ('CREATED', 'Products created'), ('CANCELLED', 'Cancelled')], db_index=True, default='REVIEW', max_length=10)),
                ('rows', models.JSONField(default=list)),
                ('review_version', models.CharField(max_length=64)),
                ('source_sha256', models.CharField(max_length=64)),
                ('source_name', models.CharField(max_length=255)),
                ('submitted_by', models.CharField(max_length=255)),
                ('submitted_by_id', models.CharField(max_length=64)),
                ('submitted_at', models.DateTimeField(auto_now_add=True)),
                ('resolved_by', models.CharField(blank=True, max_length=255)),
                ('resolved_by_id', models.CharField(blank=True, max_length=64)),
                ('resolved_at', models.DateTimeField(blank=True, null=True)),
                ('resolution_note', models.CharField(blank=True, max_length=500)),
                ('created_rows', models.JSONField(default=list)),
            ],
            options={'ordering': ['-submitted_at', '-id']},
        ),
    ]
