from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('products', '0009_product_import_batch')]

    operations = [
        migrations.CreateModel(
            name='ProductPhoto',
            fields=[
                ('product', models.OneToOneField(
                    on_delete=django.db.models.deletion.CASCADE, primary_key=True,
                    related_name='catalog_photo', serialize=False, to='products.product'
                )),
                ('image_jpeg', models.BinaryField(editable=False)),
                ('thumbnail_jpeg', models.BinaryField(editable=False)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
        ),
    ]
