import uuid
from django.db import models


class ViberConnection(models.Model):
    """Tenant-local setup metadata. Credentials are never stored here."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    channel_id = models.CharField(max_length=255)
    channel_name = models.CharField(max_length=255)
    sender_id = models.CharField(max_length=255)
    fingerprint = models.CharField(max_length=64, editable=False)
    connected_at = models.DateTimeField(auto_now=True)


class ViberPost(models.Model):
    class State(models.TextChoices):
        PENDING = 'PENDING', 'Submitting'
        SENT = 'SENT', 'Accepted by Viber'
        FAILED = 'FAILED', 'Rejected by Viber'
        UNKNOWN = 'UNKNOWN', 'Outcome uncertain'

    id = models.UUIDField(primary_key=True, editable=False)
    media_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    product = models.ForeignKey('products.Product', null=True, on_delete=models.SET_NULL)
    product_name = models.CharField(max_length=255)
    product_code = models.CharField(max_length=60)
    variants = models.JSONField(default=list)
    bundle_size = models.PositiveIntegerField(default=1)
    caption = models.CharField(max_length=768)
    image_jpeg = models.BinaryField(editable=False)
    request_hash = models.CharField(max_length=64, editable=False)
    channel_name = models.CharField(max_length=255)
    channel_id = models.CharField(max_length=255)
    state = models.CharField(max_length=12, choices=State.choices, default=State.PENDING)
    detail = models.CharField(max_length=255, blank=True, default='')
    message_token = models.CharField(max_length=100, blank=True, default='')
    created_by = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at', '-id']
