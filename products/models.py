import re
import uuid
from django.db import models
from django.utils.text import slugify

# Create your models here.
class Category(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(unique=True, blank=True,help_text="A Short label for urls")

    class Meta: 
        verbose_name_plural = 'Categories'
        
    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name
    
class Brand(models.Model):
    name = models.CharField(max_length=100)

    def __str__(self):
        return self.name
    
class Product(models.Model):
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, related_name='products')
    brand = models.ForeignKey(Brand, on_delete=models.SET_NULL, null=True, related_name='products')
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    # 🌟 ADD THIS LINE:
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.brand.name} {self.name}" if self.brand_id is not None else self.name
    
class Attribute(models.Model):
    """
    Allows tenants to define their own custom variant options.
    Examples: "Size", "Color", "Material", "Width"
    """
    name = models.CharField(max_length=100)  # e.g., "Size" or "Color"

    def __str__(self):
        return self.name

class AttributeValue(models.Model):
    """
    The specific options belonging to an attribute.
    Examples: Under "Size" -> "EU 42", "US 10". Under "Color" -> "Black", "Crimson Red"
    """
    attribute = models.ForeignKey(Attribute, on_delete=models.CASCADE, related_name='values')
    value = models.CharField(max_length=100)  # e.g., "EU 42"

    class Meta:
        unique_together = ('attribute', 'value')

    def __str__(self):
        return f"{self.attribute.name}: {self.value}"
    
class ProductVariant(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='variants')
    # SKU (Stock Keeping Unit) - The most important field for warehouse tracking
    sku = models.CharField(max_length=50, unique=True)
    # 🌟 ADD THIS: A dedicated string field for the scanner
    barcode = models.CharField(max_length=100, unique=True, null=True, blank=True)
    # # Footwear Specifics
    # size = models.CharField(max_length=20) # e.g., "US 10", "EU 42", "UK 9"
    # color = models.CharField(max_length=50)
    # # Pricing for your two business models
    attribute_values = models.ManyToManyField(AttributeValue, related_name='variants')

     # Purchase / supplier cost per unit

    cost_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        help_text="Supplier purchase cost per unit, used for profit reporting.",

    )
    wholesale_price = models.DecimalField(max_digits=10, decimal_places=2)
    online_wholesale_pack_size = models.PositiveSmallIntegerField(
        default=0, choices=[(0, "Not configured"), (4, "4 pairs"), (5, "5 pairs"), (6, "6 pairs")],
        help_text="Pairs per bundle for online wholesale orders only. 0 blocks online wholesale ordering. Prices and stock remain per pair.",
    )
    retail_price = models.DecimalField(max_digits=10, decimal_places=2)
    is_active = models.BooleanField(default=True)


    class Meta:
        constraints = [models.CheckConstraint(
            check=models.Q(online_wholesale_pack_size__in=(0, 4, 5, 6)),
            name="products_online_wholesale_pack_valid",
        )]

    def __str__(self):
        attr_string = ", ".join([str(av.value) for av in self.attribute_values.all()])
        return f"{self.product.name} ({attr_string or 'No Variants'}) - {self.sku}"


class ProductImportBatch(models.Model):
    class Status(models.TextChoices):
        REVIEW = 'REVIEW', 'Awaiting admin review'
        CREATED = 'CREATED', 'Products created'
        CANCELLED = 'CANCELLED', 'Cancelled'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference = models.CharField(max_length=80, unique=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.REVIEW, db_index=True)
    rows = models.JSONField(default=list)
    review_version = models.CharField(max_length=64)
    source_sha256 = models.CharField(max_length=64)
    source_name = models.CharField(max_length=255)
    submitted_by = models.CharField(max_length=255)
    submitted_by_id = models.CharField(max_length=64)
    submitted_at = models.DateTimeField(auto_now_add=True)
    resolved_by = models.CharField(max_length=255, blank=True)
    resolved_by_id = models.CharField(max_length=64, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolution_note = models.CharField(max_length=500, blank=True)
    created_rows = models.JSONField(default=list)

    class Meta:
        ordering = ['-submitted_at', '-id']


class ProductPhoto(models.Model):
    product = models.OneToOneField(Product, on_delete=models.CASCADE, primary_key=True, related_name='catalog_photo')
    image_jpeg = models.BinaryField(editable=False)
    thumbnail_jpeg = models.BinaryField(editable=False)
    updated_at = models.DateTimeField(auto_now=True)


class ProductNameUpdateBatch(models.Model):
    """Tenant-local immutable preview and approval audit for product names only."""
    class Status(models.TextChoices):
        REVIEW = 'REVIEW', 'Awaiting approval'
        APPLIED = 'APPLIED', 'Names updated'
        CANCELLED = 'CANCELLED', 'Cancelled'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.REVIEW, db_index=True)
    rows = models.JSONField(default=list)
    source_row_count = models.PositiveIntegerField(default=0)
    review_version = models.CharField(max_length=64)
    source_name = models.CharField(max_length=255)
    submitted_by = models.CharField(max_length=255)
    submitted_by_id = models.CharField(max_length=64)
    submitted_at = models.DateTimeField(auto_now_add=True)
    resolved_by = models.CharField(max_length=255, blank=True)
    resolved_by_id = models.CharField(max_length=64, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-submitted_at', '-id']
