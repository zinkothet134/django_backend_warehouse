from decimal import Decimal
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
    cashier = models.CharField(max_length=255, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # These values are managed only by server-side checkout / payment collection.
    amount_paid = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("0.00"),
    )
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
            models.CheckConstraint(
                check=models.Q(amount_paid__gte=0) & models.Q(amount_paid__lte=models.F("total_amount")),
                name="sales_order_paid_within_total",
            ),
        ]

    @property
    def balance_due(self):
        # Legacy orders lack reliable payment information. Do not misstate them as debts.
        if self.payment_status == "UNVERIFIED":
            return None
        return max(self.total_amount - self.amount_paid, Decimal("0.00"))

    def __str__(self):
        return f"Order #{self.id} - {self.get_order_type_display()}"


class OrderItem(models.Model):
    order = models.ForeignKey(Order, related_name="items", on_delete=models.CASCADE)
    variant = models.ForeignKey(
        "products.ProductVariant", on_delete=models.SET_NULL, null=True,
    )
    quantity = models.IntegerField(default=1)
    price_at_sale = models.DecimalField(max_digits=10, decimal_places=2)
    cost_at_sale = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("0.00"),
    )

    class Meta:
        permissions = [
            ("override_unit_price", "Can override the standard POS unit price"),
        ]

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
    order = models.ForeignKey(Order, on_delete=models.PROTECT)
    request_id = models.UUIDField(unique=True)
    printer = models.ForeignKey(ReceiptPrinter, on_delete=models.PROTECT)
    payload = models.JSONField()
    state = models.CharField(max_length=12, default="PENDING", db_index=True)
    detail = models.CharField(max_length=250, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
