"""Complete previously inspected returns, without repeating intake stock movements."""
import hashlib
import json
from collections import defaultdict
from decimal import Decimal
from django.db import transaction, IntegrityError
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from inventory.models import Stock
from products.pagination import ProductPagination
from .models import Order, CustomerReturn, ProductExchange, ProductExchangeLine, CustomerReturnSettlement
from .returns import require_admin

ZERO = Decimal("0.00")
MAX_TOTAL = Decimal("999999999999.99")
METHODS = ["CASH", "BANK", "KPAY", "AYA_PAY"]


def exchange_price(order, item, variant):
    # Same exact SKU keeps its original negotiated sale price.
    if item.variant_id == variant.pk:
        return item.price_at_sale
    return variant.wholesale_price if order.order_type == "WHOLESALE" else variant.retail_price


def settlement(order, returned, replacement, paid, method, debt, refund, refund_method, notes):
    if returned <= ZERO or replacement <= ZERO or max(returned, replacement) > MAX_TOTAL:
        raise ValidationError("Exchange value is outside supported limits.")
    difference = replacement - returned
    if difference < ZERO:
        allowance = -difference
        if order.payment_status == "UNVERIFIED" or allowance > order.adjusted_total:
            raise ValidationError("Verified payments and sufficient remaining order value are required.")
        expected_debt = min(order.balance_due, allowance)
        expected_refund = allowance - expected_debt
        if expected_refund > order.net_paid or (debt, refund) != (expected_debt, expected_refund):
            raise ValidationError("Balance changed. Reload the settlement quote before proceeding.")
        if paid or method or (bool(refund_method) != bool(refund)) or not notes.strip():
            raise ValidationError("Confirm the refund method if needed, and enter an approval reason. No upgrade payment is allowed.")
        return ZERO
    if debt or refund or refund_method or paid != difference or (difference > ZERO and method not in METHODS) or (difference == ZERO and method):
        raise ValidationError("Confirm the exact additional payment and payment method, or no payment for equal value.")
    return difference


class LineInput(serializers.Serializer):
    return_id = serializers.IntegerField(min_value=1)
    stock_id = serializers.IntegerField(min_value=1)
    expected_unit_price = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0.01"))


class ExchangeInput(serializers.Serializer):
    request_id = serializers.UUIDField()
    lines = LineInput(many=True, allow_empty=False, max_length=50)
    additional_paid = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=ZERO)
    payment_method = serializers.ChoiceField(choices=METHODS, allow_blank=True)
    expected_debt_reduction = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=ZERO, default=ZERO)
    expected_refund = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=ZERO, default=ZERO)
    refund_method = serializers.ChoiceField(choices=METHODS, allow_blank=True, default="")
    notes = serializers.CharField(max_length=2000, allow_blank=True, default="")
    confirmed = serializers.BooleanField()


def request_hash(d):
    data = {"lines": sorted([{"return_id": x["return_id"], "stock_id": x["stock_id"], "expected_unit_price": str(x["expected_unit_price"])} for x in d["lines"]], key=lambda x:x["return_id"]), "additional_paid": str(d["additional_paid"]), "payment_method": d["payment_method"], "notes": d["notes"]}
    # Keep existing request hashes for equal/upgrade retries from older clients.
    if d["expected_debt_reduction"] or d["expected_refund"] or d["refund_method"]:
        data.update(expected_debt_reduction=str(d["expected_debt_reduction"]), expected_refund=str(d["expected_refund"]), refund_method=d["refund_method"])
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def record(ex):
    return {"id": ex.pk, "request_id": str(ex.request_id), "returned_value": str(ex.returned_value), "replacement_value": str(ex.replacement_value), "additional_paid": str(ex.additional_paid), "debt_reduction": str(ex.debt_reduction), "refund_amount": str(ex.refund_amount), "refund_method": ex.refund_method, "payment_method": ex.payment_method, "notes": ex.notes, "completed_by": ex.completed_by, "created_at": ex.created_at, "lines": [{"return_id": x.customer_return_id, "quantity": x.quantity, "replacement_name": x.replacement_name, "replacement_sku": x.replacement_sku, "location": x.location_id, "original_unit_price": str(x.original_unit_price), "replacement_unit_price": str(x.replacement_unit_price)} for x in ex.lines.all()]}


class ExchangeOptions(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, order_id, return_id):
        require_admin(request)
        order = get_object_or_404(Order, pk=order_id, status="COMPLETED")
        r = get_object_or_404(CustomerReturn.objects.select_related("order_item"), pk=return_id, order_item__order=order)
        if ProductExchangeLine.objects.filter(customer_return=r).exists() or CustomerReturnSettlement.objects.filter(customer_return=r).exists():
            raise ValidationError("This return has already been exchanged.")
        search = request.query_params.get("search", "").strip()[:100]
        qs = Stock.objects.filter(quantity_on_hand__gte=r.quantity, location__is_active=True, variant__is_active=True, variant__product__is_active=True).select_related("variant__product", "location")
        if search:
            qs = qs.filter(Q(variant__sku__icontains=search) | Q(variant__barcode__icontains=search) | Q(variant__product__name__icontains=search) | Q(variant__attribute_values__value__icontains=search)).distinct()
        else:
            qs = qs.filter(variant_id=r.order_item.variant_id)
        # Apply the same positive-price rule as exchange_price before pagination,
        # so ineligible rows cannot consume the first page of eligible matches.
        item = r.order_item
        price_field = "variant__wholesale_price__gt" if order.order_type == "WHOLESALE" else "variant__retail_price__gt"
        eligible = ~Q(variant_id=item.variant_id) & Q(**{price_field: ZERO})
        if item.price_at_sale > ZERO:
            eligible |= Q(variant_id=item.variant_id)
        qs = qs.filter(eligible).order_by("variant__sku", "location_id", "pk")

        def records(stocks):
            return [{"stock_id": s.pk, "sku": s.variant.sku, "name": s.variant.product.name, "location": s.location.name, "available": s.quantity_on_hand, "unit_price": str(exchange_price(order, item, s.variant))} for s in stocks]

        if "page" in request.query_params:
            paginator = ProductPagination()
            page = paginator.paginate_queryset(qs, request, view=self)
            return paginator.get_paginated_response(records(page))
        results = records(qs[:41])
        return Response({"results": results[:40], "more": len(results)>40})


class ProductExchanges(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, order_id):
        require_admin(request)
        order = get_object_or_404(Order, pk=order_id)
        return Response([record(ex) for ex in order.product_exchanges.prefetch_related("lines")])

    def post(self, request, order_id):
        require_admin(request)
        s = ExchangeInput(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        if not d["confirmed"]:
            raise ValidationError("Confirm physical replacement and receipt of any additional payment.")
        digest = request_hash(d)
        ids = [x["return_id"] for x in d["lines"]]
        if len(ids) != len(set(ids)):
            raise ValidationError("Each return record may appear only once.")
        try:
            with transaction.atomic():
                order = get_object_or_404(Order.objects.select_for_update(), pk=order_id)
                prior = ProductExchange.objects.filter(request_id=d["request_id"]).first()
                if prior:
                    if prior.order_id != order.pk or prior.request_hash != digest:
                        raise ValidationError("Exchange reference already used with different details.")
                    return Response(record(prior))
                if order.status != "COMPLETED":
                    raise ValidationError("Only completed orders can be exchanged.")
                returns = {r.pk:r for r in CustomerReturn.objects.select_for_update(of=("self",)).select_related("order_item").filter(pk__in=ids, order_item__order=order).order_by("pk")}
                if len(returns) != len(ids) or ProductExchangeLine.objects.filter(customer_return_id__in=ids).exists() or CustomerReturnSettlement.objects.filter(customer_return_id__in=ids).exists():
                    raise ValidationError("Return not found on this order or already exchanged.")
                stock_ids = {x["stock_id"] for x in d["lines"]}
                stocks = {st.pk:st for st in Stock.objects.select_for_update(of=("self",)).select_related("variant__product", "location").filter(pk__in=stock_ids).order_by("variant_id", "pk")}
                if len(stocks) != len(stock_ids):
                    raise ValidationError("Replacement stock no longer exists.")
                returned = replacement = ZERO
                demand = defaultdict(int)
                prepared = []
                for x in d["lines"]:
                    r, st = returns[x["return_id"]], stocks[x["stock_id"]]
                    v = st.variant
                    if not (st.location.is_active and v.is_active and v.product.is_active):
                        raise ValidationError("Replacement or location is inactive.")
                    price = exchange_price(order, r.order_item, v)
                    if price <= ZERO or r.order_item.price_at_sale <= ZERO or v.cost_price < ZERO or price != x["expected_unit_price"]:
                        raise ValidationError("Price changed or is invalid. Reload replacement options before confirming.")
                    demand[st.pk] += r.quantity
                    returned += r.order_item.price_at_sale * r.quantity
                    replacement += price * r.quantity
                    prepared.append((r, st, price))
                for pk, qty in demand.items():
                    if stocks[pk].quantity_on_hand < qty:
                        raise ValidationError("Insufficient combined replacement stock. Reload stock options.")
                difference = settlement(order, returned, replacement, d["additional_paid"], d["payment_method"], d["expected_debt_reduction"], d["expected_refund"], d["refund_method"], d["notes"])
                if difference > ZERO and order.payment_status == "UNVERIFIED":
                    raise ValidationError("Reconcile legacy payments before collecting an exchange difference.")
                ex = ProductExchange.objects.create(order=order, request_id=d["request_id"], request_hash=digest, returned_value=returned, replacement_value=replacement, additional_paid=difference, debt_reduction=d["expected_debt_reduction"], refund_amount=d["expected_refund"], refund_method=d["refund_method"], payment_method=d["payment_method"], notes=d["notes"], completed_by=str(request.user))
                if ex.debt_reduction or ex.refund_amount:
                    order.return_allowance += ex.debt_reduction + ex.refund_amount
                    order.refund_paid += ex.refund_amount
                    order.payment_status = 'PAID' if order.balance_due == ZERO else 'UNPAID' if order.net_paid == ZERO else 'PARTIAL'
                    order.save(update_fields=['return_allowance','refund_paid','payment_status'])
                for r, st, price in prepared:
                    ProductExchangeLine.objects.create(exchange=ex, customer_return=r, replacement_variant=st.variant, location=st.location, replacement_name=st.variant.product.name, replacement_sku=st.variant.sku, quantity=r.quantity, original_unit_price=r.order_item.price_at_sale, replacement_unit_price=price, replacement_unit_cost=st.variant.cost_price)
                for pk, qty in demand.items():
                    st = stocks[pk]
                    st.quantity_on_hand -= qty
                    st.last_updated = timezone.now()
                    st.save(update_fields=["quantity_on_hand", "last_updated"])
                return Response(record(ex), status=201)
        except IntegrityError:
            raise ValidationError("Conflicting exchange; reload history before retrying.")
