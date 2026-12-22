import uuid

from django.db import models
from products.models import ProductVariant

# Create your models here.
class WarehouseLocation(models.Model):
    name = models.CharField(max_length=100, help_text="e.g., Main Warehouse, Storefront Backroom")
    zone = models.CharField(max_length=50, blank=True, help_text="e.g., Aisle 4, Shelf B")
    is_active = models.BooleanField(default=True)

    def __str__(self):
        if self.zone:
            return f"{self.name} - {self.zone}"
        return self.name
    
class Stock(models.Model):
    # Link to the exact SKU (Size/Color) in the products app
    variant = models.ForeignKey(ProductVariant, on_delete=models.CASCADE, related_name='stock_levels')
    
    # Link to where it is physically sitting
    location = models.ForeignKey(WarehouseLocation, on_delete=models.CASCADE, related_name='inventory')
    
    # The actual numbers
    quantity_on_hand = models.PositiveIntegerField(default=0)
    low_stock_threshold = models.PositiveIntegerField(default=5, help_text="Alert when stock drops below this number")
    
    # Tracking for timestamps
    last_updated = models.DateTimeField(auto_now=True)

    class Meta:
        # A single SKU can only have ONE stock record per physical location
        unique_together = ('variant', 'location')
        verbose_name_plural = "Stock Levels"

    def __str__(self):
        return f"{self.variant.sku} | Qty: {self.quantity_on_hand} | Loc: {self.location.name}"

    @property
    def is_low_stock(self):
        return self.quantity_on_hand <= self.low_stock_threshold

# Tenant-local bulk import approval and immutable event history. IDs and catalog
# values are snapshotted so historical records survive catalog/location changes.
class StockImportBatch(models.Model):
    class Mode(models.TextChoices):
        RECEIVE = 'RECEIVE', 'Receive stock'
        COUNT = 'COUNT', 'Physical stock count'

    class Status(models.TextChoices):
        APPROVED = 'APPROVED', 'Approved product list'
        STAGED = 'STAGED', 'Uploaded preview'
        POSTED = 'POSTED', 'Posted to inventory'
        CANCELLED = 'CANCELLED', 'Cancelled'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference = models.CharField(max_length=80, unique=True)
    mode = models.CharField(max_length=10, choices=Mode.choices)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.APPROVED, db_index=True)
    location = models.JSONField(default=dict)
    approved_rows = models.JSONField(default=list)
    approval_version = models.CharField(max_length=64)
    approved_by = models.CharField(max_length=255)
    approved_at = models.DateTimeField(auto_now_add=True)
    preview_rows = models.JSONField(default=list)
    preview_version = models.UUIDField(null=True, blank=True)
    upload_sha256 = models.CharField(max_length=64, blank=True)
    upload_name = models.CharField(max_length=255, blank=True)
    uploaded_by = models.CharField(max_length=255, blank=True)
    uploaded_by_id = models.CharField(max_length=64, blank=True)
    uploaded_at = models.DateTimeField(null=True, blank=True)
    posted_by = models.CharField(max_length=255, blank=True)
    posted_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']


class StockImportEvent(models.Model):
    batch = models.ForeignKey(StockImportBatch, on_delete=models.PROTECT, related_name='events')
    action = models.CharField(max_length=20)
    actor = models.CharField(max_length=255)
    actor_id = models.CharField(max_length=64)
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']
