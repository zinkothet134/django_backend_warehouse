import uuid
import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True
    dependencies = [
        ("products", "0010_product_photo"),
        ("sales", "0016_opening_balance"),
    ]
    operations = [
        migrations.CreateModel(
            name="ShopConfiguration",
            fields=[
                ("id", models.PositiveSmallIntegerField(default=1, editable=False, primary_key=True, serialize=False)),
                ("enabled", models.BooleanField(default=False, help_text="Publish active products and their public retail prices, excluding the hidden products below.")),
                ("shop_name", models.CharField(max_length=150)),
                ("contact_phone", models.CharField(blank=True, max_length=32, validators=[django.core.validators.RegexValidator(r"^\+?[0-9][0-9 ()-]{4,30}$", "Enter a public contact phone number.")])),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("hidden_products", models.ManyToManyField(blank=True, help_text="These products and their photos will not be visible, even if active in POS.", related_name="+", to="products.product")),
            ],
            options={"verbose_name": "Shop configuration", "verbose_name_plural": "Shop configuration"},
        ),
        migrations.AddConstraint(model_name="shopconfiguration", constraint=models.CheckConstraint(check=models.Q(id=1), name="storefront_single_config")),
        migrations.CreateModel(
            name="WholesaleAccess",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("approved", models.BooleanField(default=False)),
                ("code_digest", models.CharField(editable=False, max_length=64, unique=True)),
                ("version", models.UUIDField(default=uuid.uuid4, editable=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("customer", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="shop_wholesale_access", to="sales.customer")),
            ],
            options={"verbose_name": "Wholesale access", "verbose_name_plural": "Wholesale access"},
        ),
    ]
