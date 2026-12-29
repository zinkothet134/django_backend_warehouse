from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("storefront", "0001_initial")]
    operations = [
        migrations.AddField(model_name="shopconfiguration", name="orders_enabled",
            field=models.BooleanField(default=False, help_text="Allow customers to submit pending online orders.")),
        migrations.CreateModel(name="OnlineOrder", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("reference", models.UUIDField(editable=False, unique=True)),
            ("fingerprint", models.CharField(editable=False, max_length=64)),
            ("price_type", models.CharField(max_length=10)),
            ("customer_name", models.CharField(max_length=255)),
            ("customer_phone", models.CharField(max_length=20)),
            ("customer_address", models.TextField()),
            ("lines", models.JSONField()),
            ("total", models.DecimalField(max_digits=10, decimal_places=2)),
            ("status", models.CharField(db_index=True, default="PENDING", max_length=12)),
            ("reviewed_by", models.CharField(blank=True, max_length=255)),
            ("reviewed_at", models.DateTimeField(blank=True, null=True)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("sale", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="online_request", to="sales.order")),
            ("wholesale_access", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name="+", to="storefront.wholesaleaccess")),
        ], options={"ordering": ["-pk"]}),
    ]
