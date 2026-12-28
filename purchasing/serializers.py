"""Purchasing API serializers. Never let clients overwrite payment ledgers."""
from decimal import Decimal
from uuid import uuid4

from django.db import transaction
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from inventory.models import WarehouseLocation

from .models import (
    Supplier, PurchaseOrder, PurchaseOrderItem, SupplierPayment,
    SupplierReturnRequest, SupplierReturnDispatch, ZERO,
)


def is_business_admin(user):
    return bool(
        user and user.is_authenticated and user.is_active
        and (user.is_superuser or getattr(user, "role", None) == "ADMIN")
    )


class SupplierSerializer(serializers.ModelSerializer):
    # Explicit derived fields are read-only; changing the supplier must never
    # silently edit payable history.
    opening_balance_due = serializers.SerializerMethodField()
    po_balance_due = serializers.SerializerMethodField()
    total_payable = serializers.SerializerMethodField()
    unverified_po_count = serializers.SerializerMethodField()
    can_manage_opening_balance = serializers.SerializerMethodField()

    def _balances(self, obj):
        from .opening_balance import balances
        if not hasattr(obj, "_supplier_balance_snapshot"):
            obj._supplier_balance_snapshot = balances(obj)
        return obj._supplier_balance_snapshot

    def get_opening_balance_due(self, obj):
        return format(self._balances(obj)[0], ".2f")

    def get_po_balance_due(self, obj):
        return format(self._balances(obj)[1], ".2f")

    def get_total_payable(self, obj):
        return format(self._balances(obj)[2], ".2f")

    def get_unverified_po_count(self, obj):
        return self._balances(obj)[3]

    def get_can_manage_opening_balance(self, obj):
        from .opening_balance import can_manage
        request = self.context.get("request")
        return bool(request and can_manage(request.user))

    class Meta:
        model = Supplier
        fields = "__all__"


class PurchaseOrderItemSerializer(serializers.ModelSerializer):
    variant_sku = serializers.CharField(source="product_variant.sku", read_only=True)
    product_name = serializers.CharField(source="product_variant.product.name", read_only=True)
    purchase_order = serializers.PrimaryKeyRelatedField(read_only=True)
    id = serializers.IntegerField(required=False)
    quantity = serializers.IntegerField(min_value=1)
    unit_cost = serializers.DecimalField(
        max_digits=10, decimal_places=2, min_value=ZERO
    )
    line_total = serializers.DecimalField(
        max_digits=14, decimal_places=2, read_only=True
    )

    class Meta:
        model = PurchaseOrderItem
        fields = [
            "id", "purchase_order", "product_variant", "variant_sku", "product_name",
            "quantity", "unit_cost", "line_total",
        ]


class SupplierPaymentSerializer(serializers.ModelSerializer):
    amount = serializers.DecimalField(
        max_digits=14, decimal_places=2,
        min_value=Decimal("0.01")
    )

    class Meta:
        model = SupplierPayment
        fields = [
            "id", "purchase_order", "amount", "method", "paid_on",
            "reference", "notes", "is_opening_record", "recorded_by", "created_at",
        ]
        read_only_fields = [
            "id", "purchase_order", "is_opening_record",
            "recorded_by", "created_at",
        ]
        # Row locking + DB unique constraint handle payment retries safely.
        validators = []

    def validate_reference(self, value):
        if not value.strip():
            raise serializers.ValidationError(
                "Provide a unique payment reference to prevent duplicate retries."
            )
        return value.strip()


class SupplierReturnDispatchSerializer(serializers.ModelSerializer):
    location = serializers.IntegerField(source="stock.location_id", read_only=True)
    location_name = serializers.CharField(source="stock.location.name", read_only=True)

    class Meta:
        model = SupplierReturnDispatch
        fields = [
            "id", "stock", "location", "location_name", "quantity",
            "notes", "processed_by", "processed_at",
        ]
        read_only_fields = fields


class ConfirmSupplierReturnSerializer(serializers.Serializer):
    location = serializers.PrimaryKeyRelatedField(
        queryset=WarehouseLocation.objects.filter(is_active=True)
    )
    confirm_stock_from_order = serializers.BooleanField()
    confirm_goods_dispatched = serializers.BooleanField()
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True)

    def validate(self, attrs):
        if not attrs["confirm_stock_from_order"]:
            raise serializers.ValidationError({
                "confirm_stock_from_order":
                "Verify the footwear stock belongs to this received PO before dispatch."
            })
        if not attrs["confirm_goods_dispatched"]:
            raise serializers.ValidationError({
                "confirm_goods_dispatched":
                "Confirm the goods have physically been sent to the supplier."
            })
        return attrs


class SupplierReturnRequestSerializer(serializers.ModelSerializer):
    dispatch = SupplierReturnDispatchSerializer(read_only=True)
    estimated_value = serializers.DecimalField(
        max_digits=14, decimal_places=2, read_only=True
    )
    quantity = serializers.IntegerField(min_value=1)

    class Meta:
        model = SupplierReturnRequest
        fields = [
            "id", "purchase_order", "purchase_order_item", "quantity",
            "reason", "notes", "status", "estimated_value", "requested_by",
            "created_at", "dispatch",
        ]
        read_only_fields = [
            "id", "purchase_order", "status", "estimated_value",
            "requested_by", "created_at", "dispatch",
        ]


class OpeningPaymentSerializer(serializers.Serializer):
    """Explicitly reconcile a legacy PO; never invent historical payments."""
    confirmed = serializers.BooleanField()
    previously_paid = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=ZERO
    )
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True)

    def validate_confirmed(self, value):
        if value is not True:
            raise serializers.ValidationError("Confirm the historical payment amount.")
        return value


def purchase_action_lock(order):
    """Conservative policy shared by the UI, updates and deletion."""
    if order.status == "RECEIVED" or hasattr(order, "receipt_record"):
        return "RECEIVED"
    if order.status == "CANCELLED":
        return "CANCELLED"
    if not order.payment_tracking_verified:
        return "UNVERIFIED"
    if (order.payments.exists() or order.return_requests.exists()
            or order.claim_settlements.exists()
            or any(item.customer_return_dispatches.exists() for item in order.items.all())):
        return "RELATED_RECORDS"
    if order.status not in ("DRAFT", "ORDERED"):
        return "UNKNOWN_STATUS"
    return ""


class PurchaseOrderSerializer(serializers.ModelSerializer):
    action_lock_reason = serializers.SerializerMethodField()

    def get_action_lock_reason(self, order):
        return purchase_action_lock(order)

    items = PurchaseOrderItemSerializer(many=True)
    supplier_name = serializers.CharField(source="supplier.name", read_only=True)
    payments = SupplierPaymentSerializer(many=True, read_only=True)
    return_requests = SupplierReturnRequestSerializer(many=True, read_only=True)

    total_amount = serializers.DecimalField(
        max_digits=14, decimal_places=2, read_only=True
    )
    amount_paid = serializers.DecimalField(
        max_digits=14, decimal_places=2, read_only=True
    )
    balance_due = serializers.DecimalField(
        max_digits=14, decimal_places=2, read_only=True, allow_null=True
    )
    payment_status = serializers.CharField(read_only=True)
    return_allowance = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)
    refund_received = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)
    adjusted_total = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)
    net_paid = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)

    # Initial payment is only accepted on CREATE, not on PATCH/PUT.
    amount_paid_now = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=ZERO,
        required=False, write_only=True, default=ZERO,
    )
    initial_payment_method = serializers.ChoiceField(
        choices=SupplierPayment.METHOD_CHOICES, default="CASH",
        required=False, write_only=True,
    )

    class Meta:
        model = PurchaseOrder
        fields = [
            "id", "supplier", "supplier_name", "order_date", "expected_delivery",
            "status", "notes", "items", "payment_due_date",
            "payment_tracking_verified", "total_amount", "amount_paid",
            "balance_due", "payment_status", "payments", "return_requests",
            "return_allowance", "refund_received", "adjusted_total", "net_paid",
            "action_lock_reason",
            "amount_paid_now", "initial_payment_method",
        ]
        read_only_fields = ["order_date", "payment_tracking_verified"]

    def validate(self, attrs):
        if attrs.get("status") == "RECEIVED" and (
            self.instance is None or self.instance.status != "RECEIVED"
        ):
            raise serializers.ValidationError({"status": "Use Receive Purchase Order to confirm goods and update stock."})
        items = attrs.get("items", None)
        amount = attrs.get("amount_paid_now", ZERO)

        if self.instance is None:
            if not items:
                raise serializers.ValidationError({
                    "items": "At least one purchase item is required."
                })
            total = sum(
                (item["quantity"] * item["unit_cost"] for item in items), ZERO
            )
            if attrs.get("status") == "CANCELLED" and amount > ZERO:
                raise serializers.ValidationError({
                    "status": "Cannot create a cancelled order with a payment."
                })
            if amount > total:
                raise serializers.ValidationError({
                    "amount_paid_now": "Initial payment cannot exceed order total."
                })
            request = self.context.get("request")
            if amount > ZERO and not is_business_admin(getattr(request, "user", None)):
                raise PermissionDenied("Only a business Admin may record supplier payments.")
        else:
            if "amount_paid_now" in getattr(self, "initial_data", {}):
                raise serializers.ValidationError({
                    "amount_paid_now": "Record subsequent payments through /payments/."
                })
            if items is not None and not items:
                raise serializers.ValidationError({"items": "At least one item is required."})
            lock_reason = purchase_action_lock(self.instance)
            if lock_reason and (items is not None or "supplier" in attrs
                    or ("status" in attrs and attrs["status"] != self.instance.status)):
                raise serializers.ValidationError({"detail": "This purchase order is protected. Only notes, expected delivery and payment due date may be edited."})
            has_financial_records = (
                self.instance.payments.exists()
                or self.instance.return_requests.exists()
                or self.instance.payment_tracking_verified
                and self.instance.amount_paid > ZERO
            )
            if self.instance.status == "RECEIVED":
                if items is not None or "supplier" in attrs:
                    raise serializers.ValidationError(
                        "Received purchase orders cannot change supplier or line items."
                    )
                if attrs.get("status", "RECEIVED") != "RECEIVED":
                    raise serializers.ValidationError(
                        "Received orders require a dedicated return/stock-reversal workflow."
                    )
            if has_financial_records:
                if items is not None or "supplier" in attrs:
                    raise serializers.ValidationError(
                        "Items and supplier cannot change after payments or return requests."
                    )
                if attrs.get("status") == "CANCELLED":
                    raise serializers.ValidationError(
                        "Use an audited cancellation/refund workflow for this purchase order."
                    )
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        items_data = validated_data.pop("items")
        initial_paid = validated_data.pop("amount_paid_now", ZERO)
        initial_method = validated_data.pop("initial_payment_method", "CASH")
        purchase_order = PurchaseOrder.objects.create(
            **validated_data, payment_tracking_verified=True
        )
        PurchaseOrderItem.objects.bulk_create([
            PurchaseOrderItem(purchase_order=purchase_order, **{
                k: v for k, v in item.items() if k != "id"
            })
            for item in items_data
        ])
        if initial_paid > ZERO:
            request = self.context.get("request")
            SupplierPayment.objects.create(
                purchase_order=purchase_order,
                amount=initial_paid,
                method=initial_method,
                reference=f"INITIAL-{uuid4().hex}",
                notes="Payment received when purchase order was created",
                recorded_by=getattr(request, "user", None),
            )
        return purchase_order

    @transaction.atomic
    def update(self, instance, validated_data):
        # Revalidate immutable received PO fields under the same lock as settlements.
        instance = PurchaseOrder.objects.select_for_update().get(pk=instance.pk)
        self.instance = instance
        self.validate(validated_data)
        items_data = validated_data.pop("items", None)
        validated_data.pop("amount_paid_now", None)
        validated_data.pop("initial_payment_method", None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if items_data is not None:
            instance.items.all().delete()
            PurchaseOrderItem.objects.bulk_create([
                PurchaseOrderItem(purchase_order=instance, **{
                    k: v for k, v in item.items() if k != "id"
                }) for item in items_data
            ])
        return instance
