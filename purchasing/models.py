"""Purchasing, supplier payments and supplier-return requests.

Financial records are tenant-local because django-tenants routes these models to
its current PostgreSQL schema. Return requests intentionally do not move stock.
"""
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

from products.models import ProductVariant

ZERO = Decimal("0.00")


class Supplier(models.Model):
    name = models.CharField(max_length=255)
    contact_name = models.CharField(max_length=255, blank=True, null=True)
    email = models.EmailField(unique=True)
    phone = models.CharField(max_length=20, blank=True, null=True)
    address = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class PurchaseOrder(models.Model):
    STATUS_CHOICES = [
        ("DRAFT", "Draft"),
        ("ORDERED", "Ordered"),
        ("RECEIVED", "Received"),
        ("CANCELLED", "Cancelled"),
    ]

    # PROTECT prevents deleting a supplier with financial purchase records.
    supplier = models.ForeignKey(
        Supplier, on_delete=models.PROTECT, related_name="purchase_orders"
    )
    order_date = models.DateTimeField(auto_now_add=True)
    expected_delivery = models.DateField(blank=True, null=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="DRAFT")
    notes = models.TextField(blank=True, null=True)
    payment_due_date = models.DateField(blank=True, null=True)

    # Existing POs have no payment history: never assume they are unpaid.
    # New orders are initialized to True in PurchaseOrderSerializer.create().
    payment_tracking_verified = models.BooleanField(default=False, editable=False)

    @property
    def total_amount(self):
        return sum(
            (item.quantity * item.unit_cost for item in self.items.all()), ZERO
        )

    @property
    def amount_paid(self):
        return sum((payment.amount for payment in self.payments.all()), ZERO)

    @property
    def return_allowance(self):
        return sum((s.allowance for s in self.claim_settlements.all()), ZERO)

    @property
    def refund_received(self):
        return sum((s.refund for s in self.claim_settlements.all()), ZERO)

    @property
    def adjusted_total(self):
        return self.total_amount - self.return_allowance

    @property
    def net_paid(self):
        return self.amount_paid - self.refund_received

    @property
    def balance_due(self):
        if not self.payment_tracking_verified:
            return None
        return max(ZERO, self.adjusted_total - self.net_paid)

    @property
    def payment_status(self):
        if not self.payment_tracking_verified:
            return "UNVERIFIED"
        if self.balance_due == ZERO:
            return "PAID"
        return "UNPAID" if self.net_paid == ZERO else "PARTIAL"

    def __str__(self):
        return f"PO #{self.id} - {self.supplier.name} ({self.status})"


class PurchaseOrderItem(models.Model):
    purchase_order = models.ForeignKey(
        PurchaseOrder, on_delete=models.CASCADE, related_name="items"
    )
    product_variant = models.ForeignKey(
        ProductVariant, on_delete=models.PROTECT, related_name="purchase_items"
    )
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    unit_cost = models.DecimalField(
        max_digits=10, decimal_places=2, validators=[MinValueValidator(ZERO)]
    )

    @property
    def line_total(self):
        return self.quantity * self.unit_cost

    def __str__(self):
        return f"{self.quantity}x {self.product_variant.sku} for PO #{self.purchase_order.id}"


class SupplierPayment(models.Model):
    METHOD_CHOICES = [
        ("CASH", "Cash"),
        ("BANK", "Bank transfer"),
        ("KPAY", "KPay"),
        ("AYA_PAY", "AYA Pay"),
        ("CARD", "Card"),
        ("OTHER", "Other"),
    ]

    purchase_order = models.ForeignKey(
        PurchaseOrder, on_delete=models.PROTECT, related_name="payments"
    )
    amount = models.DecimalField(
        max_digits=14, decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    method = models.CharField(max_length=12, choices=METHOD_CHOICES, default="CASH")
    paid_on = models.DateField(default=timezone.localdate)
    reference = models.CharField(max_length=100)
    notes = models.TextField(blank=True)
    batch = models.ForeignKey("SupplierPaymentBatch", on_delete=models.PROTECT,
        null=True, blank=True, editable=False, related_name="po_payments")
    # Opening-balance entries acknowledge payments made before tracking existed.
    is_opening_record = models.BooleanField(default=False)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="supplier_payments_recorded"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["purchase_order", "reference"],
                name="uniq_supplier_payment_reference_per_po",
            ),
        ]

    def __str__(self):
        return f"Payment {self.pk} for PO #{self.purchase_order_id}"


class SupplierReturnRequest(models.Model):
    """Return request: physical dispatch is recorded separately, never an automatic credit."""
    REASON_CHOICES = [
        ("DAMAGED", "Damaged or defective"),
        ("WRONG_SIZE", "Wrong size"),
        ("WRONG_PRODUCT", "Wrong product"),
        ("OTHER", "Other"),
    ]
    STATUS_CHOICES = [
        ("REQUESTED", "Requested"),
        ("RETURNED", "Dispatched to supplier"),
        ("CANCELLED", "Cancelled"),
    ]

    purchase_order = models.ForeignKey(
        PurchaseOrder, on_delete=models.PROTECT, related_name="return_requests"
    )
    purchase_order_item = models.ForeignKey(
        PurchaseOrderItem, on_delete=models.PROTECT,
        related_name="return_requests",
    )
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    reason = models.CharField(max_length=20, choices=REASON_CHOICES)
    notes = models.TextField(blank=True)
    status = models.CharField(
        max_length=12, choices=STATUS_CHOICES, default="REQUESTED"
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="supplier_returns_requested"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    @property
    def estimated_value(self):
        return self.quantity * self.purchase_order_item.unit_cost

    def __str__(self):
        return f"Return request #{self.pk} for PO #{self.purchase_order_id}"


class SupplierReturnDispatch(models.Model):
    """One audited physical stock deduction for one confirmed supplier return.

    A supplier credit note or refund is a DIFFERENT financial event; sending
    products back must not silently reduce the supplier payable balance.
    """
    return_request = models.OneToOneField(
        SupplierReturnRequest, on_delete=models.PROTECT,
        related_name="dispatch",
    )
    stock = models.ForeignKey(
        "inventory.Stock", on_delete=models.PROTECT,
        related_name="supplier_return_dispatches",
    )
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    notes = models.TextField(blank=True)
    processed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        blank=True, related_name="supplier_returns_dispatched",
    )
    processed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-processed_at", "-pk"]

    def __str__(self):
        return f"Dispatch #{self.pk} for return #{self.return_request_id}"


class SupplierReplacementReceipt(models.Model):
    """An inspected, physically received same-SKU replacement, not a new purchase."""
    request_id = models.UUIDField(unique=True)
    warehouse_dispatch = models.ForeignKey(
        SupplierReturnDispatch, on_delete=models.PROTECT, null=True, blank=True,
        related_name="replacement_receipts",
    )
    customer_return = models.ForeignKey(
        "sales.CustomerReturn", on_delete=models.PROTECT, null=True, blank=True,
        related_name="supplier_replacement_receipts",
    )
    variant = models.ForeignKey(ProductVariant, on_delete=models.PROTECT)
    location = models.ForeignKey("inventory.WarehouseLocation", on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    notes = models.TextField(blank=True)
    received_by = models.CharField(max_length=255)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.CheckConstraint(check=models.Q(quantity__gt=0), name="purch_replacement_positive_qty"),
            models.CheckConstraint(
                check=(models.Q(warehouse_dispatch__isnull=False, customer_return__isnull=True) |
                       models.Q(warehouse_dispatch__isnull=True, customer_return__isnull=False)),
                name="purch_replacement_exactly_one_source",
            ),
        ]


class SupplierClaimSettlement(models.Model):
    """Full purchase-cost allowance for some or all outstanding dispatched pairs."""
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.PROTECT, related_name='claim_settlements')
    request_id = models.UUIDField(unique=True)
    warehouse_dispatch = models.ForeignKey(SupplierReturnDispatch, on_delete=models.PROTECT, null=True, blank=True, related_name='claim_settlements')
    customer_return = models.ForeignKey('sales.CustomerReturn', on_delete=models.PROTECT, null=True, blank=True, related_name='supplier_claim_settlements')
    quantity = models.PositiveIntegerField()
    allowance = models.DecimalField(max_digits=14, decimal_places=2)
    credit = models.DecimalField(max_digits=14, decimal_places=2)
    refund = models.DecimalField(max_digits=14, decimal_places=2)
    refund_method = models.CharField(max_length=12, blank=True)
    notes = models.TextField()
    recorded_by = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']
        constraints = [
            models.CheckConstraint(check=models.Q(quantity__gt=0, allowance__gt=0, credit__gte=0, refund__gte=0, allowance=models.F('credit')+models.F('refund')), name='purch_claim_valid_amounts'),
            models.CheckConstraint(check=models.Q(warehouse_dispatch__isnull=False, customer_return__isnull=True) | models.Q(warehouse_dispatch__isnull=True, customer_return__isnull=False), name='purch_claim_one_source'),
        ]


class PurchaseOrderReceipt(models.Model):
    """Full physical receipt or verified historical stock reconciliation."""
    purchase_order = models.OneToOneField(
        PurchaseOrder, on_delete=models.PROTECT, related_name="receipt_record"
    )
    location = models.ForeignKey("inventory.WarehouseLocation", on_delete=models.PROTECT)
    mode = models.CharField(max_length=20, choices=[
        ("ADD_STOCK", "Add newly received stock"),
        ("ALREADY_STOCKED", "Already recorded in inventory"),
    ])
    items_snapshot = models.JSONField(default=list)
    notes = models.TextField(blank=True)
    recorded_by = models.CharField(max_length=255)
    received_at = models.DateTimeField(auto_now_add=True)


class SupplierOpeningBalanceEntry(models.Model):
    """Append-only legacy payable changes, never a purchase or a stock movement."""
    KIND_CHOICES = [
        ("OPENING", "Opening payable"),
        ("CORRECTION", "Correction"),
        ("PAYMENT", "Actual payment to supplier"),
    ]
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="opening_entries")
    kind = models.CharField(max_length=12, choices=KIND_CHOICES)
    before = models.DecimalField(max_digits=12, decimal_places=2)
    delta = models.DecimalField(max_digits=12, decimal_places=2)
    after = models.DecimalField(max_digits=12, decimal_places=2)
    as_of = models.DateField()
    notes = models.TextField()
    actor = models.CharField(max_length=255)
    reference = models.UUIDField(unique=True, editable=False)
    payment_method = models.CharField(max_length=12, blank=True)
    batch = models.ForeignKey("SupplierPaymentBatch", on_delete=models.PROTECT,
        null=True, blank=True, editable=False, related_name="opening_payments")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.CheckConstraint(check=models.Q(before__gte=0, after__gte=0, after=models.F("before")+models.F("delta")) & ~models.Q(delta=0), name="supplier_opening_valid_delta"),
            models.CheckConstraint(check=(models.Q(kind="PAYMENT", delta__lt=0, payment_method__in=["CASH", "BANK", "KPAY", "AYA_PAY", "CARD", "OTHER"]) | models.Q(kind__in=["OPENING", "CORRECTION"], payment_method="")), name="supplier_opening_valid_kind"),
        ]

    def __str__(self):
        return f"{self.supplier} - {self.kind} #{self.pk}"


class SupplierPaymentProof(models.Model):
    """Private tenant-local evidence; never a financial transaction."""
    payment = models.OneToOneField(SupplierPayment, on_delete=models.PROTECT,
        null=True, blank=True, related_name="transfer_proof")
    opening_payment = models.OneToOneField(SupplierOpeningBalanceEntry, on_delete=models.PROTECT,
        null=True, blank=True, related_name="transfer_proof")
    image_jpeg = models.BinaryField(editable=False)
    digest = models.CharField(max_length=64, editable=False)
    recorded_by = models.CharField(max_length=255, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(check=(
                models.Q(payment__isnull=False, opening_payment__isnull=True) |
                models.Q(payment__isnull=True, opening_payment__isnull=False)
            ), name="supplier_proof_one_payment"),
        ]


class SupplierPaymentBatch(models.Model):
    """One actual transfer; its allocations are the existing payable ledger rows."""
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="payment_batches")
    request_id = models.UUIDField(unique=True, editable=False)
    payload_digest = models.CharField(max_length=64, editable=False)
    total_amount = models.DecimalField(max_digits=18, decimal_places=2)
    method = models.CharField(max_length=12, choices=SupplierPayment.METHOD_CHOICES)
    paid_on = models.DateField()
    external_reference = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)
    recorded_by = models.CharField(max_length=255, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    image_jpeg = models.BinaryField(null=True, editable=False)
    image_digest = models.CharField(max_length=64, blank=True, editable=False)
    proof_recorded_by = models.CharField(max_length=255, blank=True, editable=False)
    proof_recorded_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(check=models.Q(total_amount__gt=0), name="supplier_batch_positive_total"),
            models.UniqueConstraint(fields=["supplier", "method", "external_reference"],
                condition=~models.Q(external_reference=""), name="supplier_batch_unique_transfer_ref"),
        ]
