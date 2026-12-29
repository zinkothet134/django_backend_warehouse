from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("products", "0012_productvariant_online_wholesale_pack_size")]
    operations = [
        migrations.RemoveConstraint(
            model_name="productvariant", name="products_online_wholesale_pack_valid",
        ),
        migrations.AlterField(
            model_name="productvariant", name="online_wholesale_pack_size",
            field=models.PositiveSmallIntegerField(
                default=0,
                choices=[(0, "Not configured"), (3, "3 pairs"), (4, "4 pairs"), (5, "5 pairs"),
                         (6, "6 pairs"), (7, "7 pairs"), (8, "8 pairs"), (9, "9 pairs"), (10, "10 pairs")],
                help_text="Pairs per bundle for online wholesale orders only. 0 blocks online wholesale ordering. Prices and stock remain per pair.",
            ),
        ),
        migrations.AddConstraint(
            model_name="productvariant",
            constraint=models.CheckConstraint(
                check=models.Q(online_wholesale_pack_size__in=(0, 3, 4, 5, 6, 7, 8, 9, 10)),
                name="products_online_wholesale_pack_valid",
            ),
        ),
    ]
