from django.db import migrations, models
from django.db.models import OuterRef, Subquery


def freeze_current_names(apps, schema_editor):
    """The old application displayed live names, so preserve those visible at rollout."""
    OrderItem = apps.get_model('sales', 'OrderItem')
    Variant = apps.get_model('products', 'ProductVariant')
    alias = schema_editor.connection.alias
    names = Variant.objects.using(alias).filter(pk=OuterRef('variant_id')).values('product__name')[:1]
    OrderItem.objects.using(alias).filter(
        variant_id__isnull=False, product_name_at_sale__isnull=True,
    ).update(product_name_at_sale=Subquery(names))


class Migration(migrations.Migration):
    dependencies = [
        ('sales', '0014_order_actions_and_cart_drafts'),
        ('products', '0010_product_photo'),
    ]
    operations = [
        migrations.AddField(
            model_name='orderitem',
            name='product_name_at_sale',
            field=models.CharField(max_length=255, null=True, blank=True, editable=False),
        ),
        migrations.RunPython(freeze_current_names, migrations.RunPython.noop),
    ]
