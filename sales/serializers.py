from decimal import Decimal
from django.db.models import Q

from django.db import transaction
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from inventory.models import Stock
from .models import Customer, Order, OrderItem, OrderPayment
from .debt_checkout import lock_debt_account, validated_plan, settle_old_debts


def can_override_unit_price(user):
    """Authorize based on server-side tenant user roles, never posted role data."""
    return bool(
        user is not None
        and user.is_authenticated
        and user.is_active
        and (user.is_superuser or getattr(user, "role", None) == "ADMIN")
    )


class OrderItemSerializer(serializers.ModelSerializer):
    sku = serializers.ReadOnlyField(source="variant.sku")
    product_name = serializers.ReadOnlyField(source="display_product_name")
    line_total = serializers.ReadOnlyField()
    cost_total = serializers.ReadOnlyField()
    profit_total = serializers.ReadOnlyField()

    # Optional for older frontend clients; the server uses the standard price
    # when the field is omitted.
    price_at_sale = serializers.DecimalField(
        max_digits=10, decimal_places=2,
        min_value=Decimal("0.01"), required=False,
    )
    quantity = serializers.IntegerField(min_value=1)

    class Meta:
        model = OrderItem
        fields = [
            "id", "variant", "sku", "product_name", "quantity",
            "price_at_sale", "cost_at_sale", "line_total",
            "cost_total", "profit_total",
        ]
        read_only_fields = [
            "cost_at_sale", "line_total", "cost_total", "profit_total",
        ]


class OrderPaymentSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderPayment
        fields = [
            "id", "amount", "payment_method", "notes", "received_by",
            "source", "client_reference", "created_at",
        ]
        read_only_fields = fields


class CollectPaymentSerializer(serializers.Serializer):
    amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal("0.01"),
    )
    payment_method = serializers.CharField(max_length=50)
    notes = serializers.CharField(required=False, allow_blank=True, max_length=2000)
    # Required for retry safety, e.g. crypto.randomUUID() in React.
    client_reference = serializers.UUIDField()


class OrderSerializer(serializers.ModelSerializer):
    items = OrderItemSerializer(many=True)
    apply_excess_to_debt = serializers.BooleanField(write_only=True, required=False, default=False)
    debt_checkout_reference = serializers.UUIDField(write_only=True, required=False)
    payments = OrderPaymentSerializer(many=True, read_only=True)
    cashier_name = serializers.CharField(source="cashier", read_only=True)
    customer_email = serializers.EmailField(write_only=True, required=False, allow_blank=True)
    customer_phone = serializers.CharField(write_only=True, required=False, allow_blank=True)
    customer_address = serializers.CharField(write_only=True, required=False, allow_blank=True)
    amount_paid = serializers.DecimalField(
        max_digits=10, decimal_places=2,
        min_value=Decimal("0.00"), required=False,
    )
    delivery_fee = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0.00"), required=False)
    adjusted_total = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    net_paid = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    balance_due = serializers.DecimalField(
        max_digits=10, decimal_places=2, read_only=True, allow_null=True,
    )

    class Meta:
        model = Order
        fields = [
            "id", "cashier", "cashier_name", "customer", "customer_name",
            "status", "total_amount", "delivery_fee", "payment_method", "created_at",
            "items", "order_type", "customer_email", "customer_phone",
            "customer_address", "amount_paid", "balance_due", "return_allowance", "refund_paid", "adjusted_total", "net_paid",
            "payment_status", "payment_due_date", "payment_notes", "payments",
            "apply_excess_to_debt", "debt_checkout_reference",
        ]
        read_only_fields = [
            "cashier", "status", "total_amount", "payment_status", "balance_due",
            "created_at", "payments", "return_allowance", "refund_paid", "adjusted_total", "net_paid",
        ]

    def validate_items(self, value):
        if not value:
            raise serializers.ValidationError("An order must contain at least one item.")
        if any(not item.get("variant") for item in value):
            raise serializers.ValidationError("Each item must identify an existing product variant.")
        variants = [item["variant"].pk for item in value]
        if len(variants) != len(set(variants)):
            raise serializers.ValidationError("Combine duplicate variants into one cart line.")
        return value

    def update(self, instance, validated_data):
        # Financial/stock changes must never bypass the payment ledger or
        # checkout stock deductions. Use a dedicated refund workflow later.
        raise serializers.ValidationError(
            "Orders cannot be edited after checkout. Use the payments endpoint for collections."
        )

    @transaction.atomic
    def create(self, validated_data):
        items_data = validated_data.pop("items")
        delivery_fee = validated_data.pop("delivery_fee", Decimal("0.00"))
        initial_paid = validated_data.pop("amount_paid", None)
        apply_excess = validated_data.pop("apply_excess_to_debt", False)
        debt_reference = validated_data.pop("debt_checkout_reference", None)
        c_email = (validated_data.pop("customer_email", "") or "").strip()
        if c_email.lower() == "default@gmail.com":
            c_email = ""
        c_phone = (validated_data.pop("customer_phone", "") or "").strip()
        c_address = (validated_data.pop("customer_address", "") or "").strip()
        c_name = (validated_data.pop("customer_name", "") or "").strip()
        customer = validated_data.pop("customer", None)
        request = self.context.get("request")
        if delivery_fee > 0 and (not request or not can_override_unit_price(request.user)):
            raise PermissionDenied("Only a business Admin can add a delivery fee.")
        old_orders = []
        if apply_excess:
            customer, old_orders = lock_debt_account(customer, request, debt_reference)
        elif debt_reference is not None:
            raise serializers.ValidationError({"amount_paid": "Debt payment option must be selected."})

        # Validate negotiated prices and available stock before writing an order.
        # These rows are locked to avoid stock races between simultaneous cashiers.
        prepared = []
        total = Decimal("0.00")
        for item in sorted(items_data, key=lambda data: data["variant"].pk):
            variant = item["variant"]
            if not variant.is_active or not variant.product.is_active:
                raise serializers.ValidationError({"items": "Inactive product cannot be sold."})
            quantity = item["quantity"]
            list_price = (
                variant.wholesale_price if validated_data.get("order_type") == "WHOLESALE"
                else variant.retail_price
            )
            list_price = Decimal(str(list_price))
            requested_price = item.get("price_at_sale", list_price)

            if requested_price != list_price:
                if not request or not can_override_unit_price(request.user):
                    raise PermissionDenied(
                        "Only a business Admin can override a POS unit price."
                    )

            stock = (
                Stock.objects.select_for_update()
                .filter(variant=variant, location__is_active=True, quantity_on_hand__gte=quantity)
                .order_by("pk").first()
            )
            if not stock:
                raise serializers.ValidationError({
                    "items": f"Insufficient stock for SKU: {variant.sku}."
                })

            prepared.append((variant, stock, quantity, requested_price))
            total += requested_price * quantity

        # Keep the existing model's monetary precision.
        if total <= 0 or total > Decimal("99999999.99"):
            raise serializers.ValidationError({"items": "Order total is outside supported limits."})

        total += delivery_fee
        if total > Decimal("99999999.99"):
            raise serializers.ValidationError({"delivery_fee": "Total including delivery exceeds supported limits."})

        received = total if initial_paid is None else initial_paid
        debt_plan = []
        if received > total:
            if not apply_excess:
                raise serializers.ValidationError({"amount_paid": "Select payment of earlier debts to receive more than the sale total."})
            debt_plan = validated_plan(received - total, old_orders, opening_customer=customer)
        elif apply_excess:
            raise serializers.ValidationError({"amount_paid": "No excess remains to pay old debts. Review the current sale total."})
        paid = min(received, total)
        due = total - paid

        if customer:
            if c_name and c_name != customer.name.strip():
                raise serializers.ValidationError({"customer_name": "Selected customer name does not match. Select the customer again."})
            c_name = customer.name
            c_phone = (customer.phone or "").strip()
            c_email = (customer.email or "").strip()
            if c_email.lower() == "default@gmail.com":
                c_email = ""
        if due > 0 and (not c_name or not (c_email or c_phone)):
            raise serializers.ValidationError({
                "customer_name": [
                    "A customer name and phone number or email are required for credit sales."
                ]
            })

        if not customer and c_name:
            contacts = Q()
            if c_phone:
                contacts |= Q(phone=c_phone)
            if c_email:
                contacts |= Q(email__iexact=c_email)
            matches = list(Customer.objects.filter(contacts).order_by("pk")[:2]) if contacts else []
            if matches:
                candidate = matches[0]
                if (len(matches) != 1 or candidate.name.strip().casefold() != c_name.casefold()
                        or (c_phone and c_phone != (candidate.phone or "").strip())
                        or (c_email and c_email.casefold() != (candidate.email or "").strip().casefold())):
                    raise serializers.ValidationError({"customer": "Existing or ambiguous contact. Select the correct customer account before checkout."})
                customer = candidate
                c_name = customer.name
            else:
                customer = Customer.objects.create(
                    name=c_name, email=c_email or None,
                    phone=c_phone or None, address=c_address or None,
                )

        # Preserve a supplied address when the customer has none.
        if customer and c_address and not (customer.address or "").strip():
            Customer.objects.filter(
                pk=customer.pk,
                address=customer.address,
            ).update(address=c_address)

        payment_due_date = validated_data.pop("payment_due_date", None)
        payment_notes = validated_data.pop("payment_notes", "")
        order = Order.objects.create(
            **validated_data,
            customer=customer,
            customer_name=c_name or None,
            total_amount=total,
            delivery_fee=delivery_fee,
            amount_paid=paid,
            payment_status=("PAID" if due == 0 else "UNPAID" if paid == 0 else "PARTIAL"),
            payment_due_date=payment_due_date if due > 0 else None,
            payment_notes=payment_notes,
        )

        for variant, stock, quantity, requested_price in prepared:
            OrderItem.objects.create(
                order=order, variant=variant, quantity=quantity, deducted_stock=stock,
                product_name_at_sale=variant.product.name,
                price_at_sale=requested_price,
                cost_at_sale=variant.cost_price or Decimal("0.00"),
            )
            stock.quantity_on_hand -= quantity
            stock.save(update_fields=["quantity_on_hand"])

        if paid > 0:
            OrderPayment.objects.create(
                order=order, amount=paid,
                payment_method=order.payment_method,
                notes=payment_notes,
                received_by=str(request.user) if request else (order.cashier or ""),
                source="CHECKOUT",
            )
        try:
            settle_old_debts(order, debt_plan, debt_reference,
                             str(request.user) if request else (order.cashier or ""), payment_notes)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"amount_paid": exc.messages}) from exc
        return order


class CustomerSerializer(serializers.ModelSerializer):
    total_orders = serializers.IntegerField(read_only=True)
    total_spent = serializers.DecimalField(
        max_digits=12, decimal_places=2, read_only=True,
    )
    outstanding_balance = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)
    opening_balance_due = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)
    pos_outstanding_balance = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)
    unverified_order_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Customer
        fields = [
            "id", "name", "email", "phone", "address",
            "total_orders", "total_spent", "outstanding_balance", "opening_balance_due",
            "pos_outstanding_balance", "unverified_order_count", "created_at",
        ]
