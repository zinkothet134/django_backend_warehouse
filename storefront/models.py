import uuid
from django.core.validators import RegexValidator
from django.db import models


class ShopConfiguration(models.Model):
    """One explicit, default-disabled public storefront per existing tenant."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    enabled = models.BooleanField(default=False, help_text="Publish active products and their public retail prices, excluding the hidden products below.")
    shop_name = models.CharField(max_length=150)
    contact_phone = models.CharField(max_length=32, blank=True, validators=[
        RegexValidator(r"^\+?[0-9][0-9 ()-]{4,30}$", "Enter a public contact phone number.")
    ])
    hidden_products = models.ManyToManyField("products.Product", blank=True, related_name="+",
        help_text="These products and their photos will not be visible, even if active in POS.")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Shop configuration"
        verbose_name_plural = "Shop configuration"
        constraints = [models.CheckConstraint(check=models.Q(id=1), name="storefront_single_config")]

    def __str__(self):
        return self.shop_name


class WholesaleAccess(models.Model):
    """Access only to the wholesale catalog; never a staff auth account."""
    customer = models.OneToOneField("sales.Customer", on_delete=models.CASCADE, related_name="shop_wholesale_access")
    approved = models.BooleanField(default=False)
    code_digest = models.CharField(max_length=64, unique=True, editable=False)
    version = models.UUIDField(default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Wholesale access"
        verbose_name_plural = "Wholesale access"

    def __str__(self):
        return f"Wholesale access #{self.pk}"
