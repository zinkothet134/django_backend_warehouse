from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("products", "0011_product_name_update_batch")]
    operations = [
        migrations.AddField(
            model_name="productvariant",
            name="online_wholesale_pack_size",
            field=models.PositiveSmallIntegerField(
                default=0,
                choices=[(0, "Not configured"), (4, "4 pairs"), (5, "5 pairs"), (6, "6 pairs")],
                help_text="Pairs per bundle for online wholesale orders only. 0 blocks online wholesale ordering. Prices and stock remain per pair.",
            ),
        ),
        migrations.AddConstraint(
            model_name="productvariant",
            constraint=models.CheckConstraint(
                check=models.Q(online_wholesale_pack_size__in=(0, 4, 5, 6)),
                name="products_online_wholesale_pack_valid",
            ),
        ),
    ]
