from decimal import Decimal
import uuid
from django.db import models


class Customer(models.Model):
    name = models.CharField(max_length=255)
    email = models.EmailField(blank=True, null=True)
    phone = models.CharField(max_length=20, blank=True, null=True)
    address = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class Order(models.Model):
    ORDER_TYPE_CHOICES = [
        ("RETAIL", "Retail"),
        ("WHOLESALE", "Wholesale"),
    ]
    PAYMENT_STATUS_CHOICES = [
        ("UNVERIFIED", "Unverified legacy payment"),
        ("UNPAID", "Unpaid"),
        ("PARTIAL", "Partially paid"),
        ("PAID", "Paid"),
    ]

    customer = models.ForeignKey(
        Customer, on_delete=models.SET_NULL, null=True, blank=True,
    )
    customer_name = models.CharField(max_length=255, blank=True, null=True)
    order_type = models.CharField(
        max_length=20, choices=ORDER_TYPE_CHOICES, default="RETAIL", db_index=True,
    )
    payment_method = models.CharField(max_length=50, default="CASH")
    status = models.CharField(max_length=50, default="COMPLETED")
    total_amount = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("0.00"),
    )
    delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    cashier = models.CharField(max_length=255, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # These values are managed only by server-side checkout / payment collection.
    amount_paid = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("0.00"),
    )
    return_allowance = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    refund_paid = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    payment_status = models.CharField(
        max_length=12, choices=PAYMENT_STATUS_CHOICES,
        default="UNPAID", db_index=True,
    )
    payment_due_date = models.DateField(null=True, blank=True)
    payment_notes = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["created_at", "order_type"]),
            models.Index(fields=["status"]),
        ]
        constraints = [
            models.CheckConstraint(check=models.Q(delivery_fee__gte=0, delivery_fee__lte=models.F("total_amount")), name="sales_order_delivery_fee_valid"),
            models.CheckConstraint(
                check=models.Q(amount_paid__gte=0) & models.Q(amount_paid__lte=models.F("total_amount")),
                name="sales_order_paid_within_total",
            ),
            models.CheckConstraint(check=models.Q(return_allowance__gte=0, refund_paid__gte=0) & models.Q(return_allowance__lte=models.F("total_amount"), refund_paid__lte=models.F("amount_paid")) & models.Q(amount_paid__lte=models.F("total_amount") - models.F("return_allowance") + models.F("refund_paid")), name="sales_order_return_limits"),
        ]

    @property
    def adjusted_total(self):
        return self.total_amount - self.return_allowance

    @property
    def net_paid(self):
        return self.amount_paid - self.refund_paid

    @property
    def balance_due(self):
        if self.status == "VOID":
            return Decimal("0.00")
        # Legacy orders lack reliable payment information. Do not misstate them as debts.
        if self.payment_status == "UNVERIFIED":
            return None
        return max(self.adjusted_total - self.net_paid, Decimal("0.00"))

    def __str__(self):
        return f"Order #{self.id} - {self.get_order_type_display()}"


class OrderItem(models.Model):
    order = models.ForeignKey(Order, related_name="items", on_delete=models.CASCADE)
    variant = models.ForeignKey(
        "products.ProductVariant", on_delete=models.SET_NULL, null=True,
    )
    deducted_stock = models.ForeignKey("inventory.Stock", null=True, blank=True, on_delete=models.PROTECT, related_name="sold_order_items")
    # Name as displayed at checkout, independent of future catalog renames.
    product_name_at_sale = models.CharField(max_length=255, null=True, blank=True, editable=False)
    quantity = models.IntegerField(default=1)
    price_at_sale = models.DecimalField(max_digits=10, decimal_places=2)
    cost_at_sale = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("0.00"),
    )

    class Meta:
        permissions = [
            ("override_unit_price", "Can override the standard POS unit price"),
        ]

    def save(self, *args, **kwargs):
        if self._state.adding and self.product_name_at_sale is None and self.variant_id:
            self.product_name_at_sale = self.variant.product.name
        super().save(*args, **kwargs)

    @property
    def display_product_name(self):
        if self.product_name_at_sale is not None:
            return self.product_name_at_sale
        return self.variant.product.name if self.variant_id else None

    @property
    def line_total(self):
        return self.quantity * self.price_at_sale

    @property
    def cost_total(self):
        return self.quantity * self.cost_at_sale

    @property
    def profit_total(self):
        return self.line_total - self.cost_total

    def __str__(self):
        return f"{self.quantity}x for Order #{self.order_id}"


class OrderPayment(models.Model):
    SOURCE_CHOICES = [
        ("CHECKOUT", "Initial checkout payment"),
        ("FOLLOWUP", "Later collection"),
    ]
    order = models.ForeignKey(
        Order, related_name="payments", on_delete=models.PROTECT,
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    payment_method = models.CharField(max_length=50, default="CASH")
    notes = models.TextField(blank=True, default="")
    received_by = models.CharField(max_length=255, blank=True, default="")
    source = models.CharField(max_length=12, choices=SOURCE_CHOICES)
    # A client-generated UUID makes follow-up payments safe to retry.
    client_reference = models.UUIDField(null=True, blank=True, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                check=models.Q(amount__gt=0),
                name="sales_orderpayment_amount_positive",
            ),
        ]

    def __str__(self):
        return f"Payment {self.pk} on order {self.order_id}: {self.amount}"


class ReceiptPrinter(models.Model):
    # One local print agent per tenant for this initial release.
    name = models.CharField(max_length=80, unique=True)
    token_hash = models.CharField(max_length=64, unique=True, editable=False)
    enabled = models.BooleanField(default=True)


class ReceiptPrintJob(models.Model):
    order = models.ForeignKey(Order, on_delete=models.PROTECT, null=True, blank=True)
    document_kind = models.CharField(max_length=20, default="SALE", db_index=True)
    request_id = models.UUIDField(unique=True)
    printer = models.ForeignKey(ReceiptPrinter, on_delete=models.PROTECT)
    payload = models.JSONField()
    state = models.CharField(max_length=12, default="PENDING", db_index=True)
    detail = models.CharField(max_length=250, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    claimed_at = models.DateTimeField(null=True, blank=True)


class CustomerReturn(models.Model):
    """Physical return ledger; never changes original sale or payments."""
    order_item = models.ForeignKey(OrderItem, on_delete=models.PROTECT, related_name="customer_returns")
    request_id = models.UUIDField(unique=True)
    quantity = models.PositiveIntegerField()
    reason = models.CharField(max_length=20)
    disposition = models.CharField(max_length=20)
    notes = models.TextField(blank=True)
    location = models.ForeignKey("inventory.WarehouseLocation", null=True, blank=True, on_delete=models.PROTECT)
    received_by = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)
    supplier_item = models.ForeignKey("purchasing.PurchaseOrderItem", null=True, blank=True, on_delete=models.PROTECT, related_name="customer_return_dispatches")
    dispatched_at = models.DateTimeField(null=True, blank=True)
    dispatched_by = models.CharField(max_length=255, blank=True)
    dispatch_notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-id"]
        constraints = [models.CheckConstraint(check=models.Q(quantity__gt=0), name="sales_customer_return_positive_qty")]


class ProductExchange(models.Model):
    """Immutable completion record; extra payment is not an OrderPayment."""
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="product_exchanges")
    request_id = models.UUIDField(unique=True)
    request_hash = models.CharField(max_length=64)
    returned_value = models.DecimalField(max_digits=14, decimal_places=2)
    replacement_value = models.DecimalField(max_digits=14, decimal_places=2)
    additional_paid = models.DecimalField(max_digits=14, decimal_places=2)
    debt_reduction = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    refund_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    refund_method = models.CharField(max_length=50, blank=True, default="")
    payment_method = models.CharField(max_length=50, blank=True)
    notes = models.TextField(blank=True)
    completed_by = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.CheckConstraint(check=models.Q(returned_value__gte=0, replacement_value__gte=0, additional_paid__gte=0, debt_reduction__gte=0, refund_amount__gte=0) & models.Q(replacement_value=models.F("returned_value") + models.F("additional_paid") - models.F("debt_reduction") - models.F("refund_amount")) & (models.Q(additional_paid=0) | models.Q(debt_reduction=0, refund_amount=0)), name="sales_exchange_balanced_v2"),
        ]


class ProductExchangeLine(models.Model):
    exchange = models.ForeignKey(ProductExchange, on_delete=models.PROTECT, related_name="lines")
    customer_return = models.OneToOneField(CustomerReturn, on_delete=models.PROTECT, related_name="exchange_line")
    replacement_variant = models.ForeignKey("products.ProductVariant", on_delete=models.PROTECT)
    location = models.ForeignKey("inventory.WarehouseLocation", on_delete=models.PROTECT)
    replacement_name = models.CharField(max_length=255)
    replacement_sku = models.CharField(max_length=50)
    quantity = models.PositiveIntegerField()
    original_unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    replacement_unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    replacement_unit_cost = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        constraints = [models.CheckConstraint(check=models.Q(quantity__gt=0, original_unit_price__gt=0, replacement_unit_price__gt=0, replacement_unit_cost__gte=0), name="sales_exchange_line_valid")]


class CustomerReturnSettlement(models.Model):
    """Append-only full allowance for one inspected return; no stock movement."""
    customer_return = models.OneToOneField(CustomerReturn, on_delete=models.PROTECT, related_name="financial_settlement")
    request_id = models.UUIDField(unique=True)
    allowance = models.DecimalField(max_digits=10, decimal_places=2)
    debt_reduction = models.DecimalField(max_digits=10, decimal_places=2)
    refund_amount = models.DecimalField(max_digits=10, decimal_places=2)
    refund_method = models.CharField(max_length=50, blank=True)
    notes = models.TextField()
    approved_by = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        constraints = [models.CheckConstraint(check=models.Q(allowance__gt=0, debt_reduction__gte=0, refund_amount__gte=0) & models.Q(allowance=models.F("debt_reduction")+models.F("refund_amount")), name="sales_return_settlement_balanced")]


class OrderActionAudit(models.Model):
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="action_audit")
    action = models.CharField(max_length=10)
    actor = models.CharField(max_length=255)
    reason = models.TextField()
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)


class CartDraft(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner_id = models.CharField(max_length=64, db_index=True)
    snapshot = models.JSONField(default=dict)
    revision = models.PositiveIntegerField(default=1)
    cancelled = models.BooleanField(default=False)
    completed_order = models.OneToOneField(Order, null=True, blank=True, on_delete=models.PROTECT)
    checkout_hash = models.CharField(max_length=64, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class OpeningBalanceEntry(models.Model):
    """Append-only pre-POS receivable ledger. Never creates a sale."""
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="opening_balance_entries")
    kind = models.CharField(max_length=12, choices=[("OPENING", "Opening balance"), ("CORRECTION", "Balance correction"), ("PAYMENT", "Payment received")])
    delta = models.DecimalField(max_digits=12, decimal_places=2)
    before = models.DecimalField(max_digits=12, decimal_places=2)
    after = models.DecimalField(max_digits=12, decimal_places=2)
    as_of = models.DateField(help_text="Paper balance date or payment date")
    notes = models.TextField()
    actor = models.CharField(max_length=255)
    payment_method = models.CharField(max_length=50, blank=True, default="")
    reference = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    checkout_order = models.ForeignKey(Order, on_delete=models.PROTECT, null=True, blank=True, related_name="opening_balance_payments")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        verbose_name = "Opening balance entry"
        verbose_name_plural = "Opening balance history"
        constraints = [
            models.CheckConstraint(check=models.Q(before__gte=0, after__gte=0) & models.Q(after=models.F("before") + models.F("delta")) & ~models.Q(delta=0), name="sales_opening_balance_math"),
            models.CheckConstraint(check=(models.Q(kind="PAYMENT", delta__lt=0) & ~models.Q(payment_method="")) | (models.Q(kind__in=["OPENING", "CORRECTION"], payment_method="", checkout_order__isnull=True)), name="sales_opening_entry_kind"),
        ]

    def __str__(self):
        return f"{self.customer_id}: {self.get_kind_display()} ({self.delta})"
