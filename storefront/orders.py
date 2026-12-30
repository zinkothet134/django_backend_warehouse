"""Tenant-local requests and explicit admin conversion using normal POS checkout."""
import hashlib
import json
from decimal import Decimal
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from rest_framework import serializers
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.pagination import PageNumberPagination
from .models import OnlineOrder, ShopConfiguration, WholesaleAccess
from .security import current_schema, wholesale_access
from .catalog import visible_products
from .views import ShopView
from products.pack_sizes import BUNDLE_SIZES
from products.models import ProductVariant
from inventory.models import Stock
from sales.serializers import OrderSerializer


class ReviewRequired(APIException):
    status_code = 409
    default_detail = "Prices or availability changed; review the order again."
    default_code = "review_required"


class BundleRequired(ReviewRequired):
    default_detail = {"bundle": "Wholesale bundle size or quantity changed. Select whole bundles again."}
    default_code = "bundle_required"


class LineInput(serializers.Serializer):
    variant = serializers.IntegerField(min_value=1, max_value=9223372036854775807)
    quantity = serializers.IntegerField(min_value=1, max_value=1000)
    unit_price = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0.01"))
    # Optional for older receipt retries. New wholesale requests must specify it.
    pack_size = serializers.IntegerField(required=False, min_value=min(BUNDLE_SIZES), max_value=max(BUNDLE_SIZES))


class RequestInput(serializers.Serializer):
    reference = serializers.UUIDField()
    price_type = serializers.ChoiceField(choices=["retail", "wholesale"])
    customer_name = serializers.CharField(max_length=255)
    customer_phone = serializers.RegexField(r"^\+?[0-9][0-9 ()-]{4,18}$", max_length=20)
    customer_address = serializers.CharField(max_length=1000)
    delivery_fee_requested = serializers.BooleanField(required=False)
    lines = LineInput(many=True, min_length=1, max_length=30)

    def validate(self, data):
        if "delivery_fee" in self.initial_data:
            raise ValidationError({"delivery_fee": "Only shop administrators can set delivery fees."})
        return data

    def validate_lines(self, lines):
        if len({row["variant"] for row in lines}) != len(lines):
            raise ValidationError("Combine duplicate variants.")
        return sorted(lines, key=lambda row: row["variant"])


class ReferenceInput(serializers.Serializer):
    reference = serializers.UUIDField()


class OrderThrottle(SimpleRateThrottle):
    scope = "shop_online_order"
    def get_rate(self):
        return "20/min"
    def get_cache_key(self, request, view):
        return f"shop_order:{current_schema()}:{self.get_ident(request)}"


def receipt(order):
    result = {"reference": str(order.reference), "number": order.pk, "status": order.status}
    # Legacy clients retain their exact receipt shape if no fee is charged.
    if order.delivery_fee_requested is not None or order.delivery_fee:
        result.update(merchandise_total=str(order.total),
                      delivery_fee=str(order.delivery_fee) if order.delivery_fee is not None else None,
                      checkout_total=str(order.total + order.delivery_fee) if order.delivery_fee is not None else None)
    return result


def review_lines(config, records, mode, lock=False, existing_order=False):
    variants = ProductVariant.objects.filter(pk__in=[r["variant"] for r in records],
        is_active=True, product_id__in=visible_products(config).values("pk")).select_related("product").order_by("pk")
    if lock:
        variants = variants.select_for_update()
    by_id = {v.pk: v for v in variants}
    lines, total = [], Decimal("0.00")
    for row in records:
        v = by_id.get(row["variant"])
        if not v:
            raise ReviewRequired()
        # Legacy pending requests were accepted before bundles existed. Preserve
        # their original pair quantities. New requests must match the live SKU
        # configuration on both submission and approval.
        bundle = None
        if mode == "wholesale" and (not existing_order or "pack_size" in row):
            bundle = v.online_wholesale_pack_size
            if bundle not in BUNDLE_SIZES or row.get("pack_size") != bundle or row["quantity"] % bundle:
                raise BundleRequired()
        elif mode == "retail" and "pack_size" in row:
            raise BundleRequired()
        price = v.wholesale_price if mode == "wholesale" else v.retail_price
        if price <= 0 or price != Decimal(row["unit_price"]):
            raise ReviewRequired()
        if not Stock.objects.filter(variant=v, location__is_active=True,
                quantity_on_hand__gte=row["quantity"]).exists():
            raise ReviewRequired("Insufficient stock for one or more items.")
        total += price * row["quantity"]
        lines.append({"variant": v.pk, "sku": v.sku, "product_name": v.product.name,
                      "quantity": row["quantity"], "unit_price": format(price, ".2f"),
                      **({"pack_size": bundle} if bundle else {})})
    if not Decimal("0") < total <= Decimal("99999999.99"):
        raise ValidationError("Order total is outside supported limits.")
    return lines, total


class SubmitOrder(ShopView):
    throttle_classes = [OrderThrottle]

    @transaction.atomic
    def post(self, request):
        form = RequestInput(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        # Serialize submissions within this tenant; protect the unique retry key.
        config = get_object_or_404(ShopConfiguration.objects.select_for_update(), pk=1, enabled=True)
        access = wholesale_access(request, lock=True)
        mode = "wholesale" if access else "retail"
        if data["price_type"] != mode:
            raise ReviewRequired("Pricing access changed.")
        fp = hashlib.sha256(json.dumps([access.pk if access else None, data],
            sort_keys=True, default=str).encode()).hexdigest()
        prior = OnlineOrder.objects.filter(reference=data["reference"]).first()
        if prior:
            if prior.fingerprint != fp:
                raise ReviewRequired("Request reference already used.")
            return Response(receipt(prior))
        if not config.orders_enabled:
            raise PermissionDenied("Online orders are disabled.")
        lines, total = review_lines(config, data["lines"], mode, lock=True)
        order = OnlineOrder.objects.create(reference=data["reference"], fingerprint=fp,
            price_type=mode, customer_name=data["customer_name"], customer_phone=data["customer_phone"],
            customer_address=data["customer_address"], wholesale_access=access, lines=lines, total=total,
            delivery_fee_requested=data.get("delivery_fee_requested"))
        return Response(receipt(order), status=201)


class OrderStatus(APIView):
    # A high-entropy UUID is the receipt secret. Return only status and, for
    # fee-aware requests, aggregate amounts. Never expose names, individual
    # prices, customer IDs or line items. POST keeps the secret out of URLs.
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [OrderThrottle]

    def post(self, request):
        current_schema()
        form = ReferenceInput(data=request.data)
        form.is_valid(raise_exception=True)
        order = get_object_or_404(OnlineOrder, reference=form.validated_data["reference"])
        return Response(receipt(order))

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        add_never_cache_headers(response)
        return response


def staff_row(order):
    return {**receipt(order), "created_at": order.created_at.isoformat(), "price_type": order.price_type,
            "customer_name": order.customer_name, "customer_phone": order.customer_phone,
            "customer_address": order.customer_address, "lines": order.lines, "total": str(order.total),
            "sale_id": order.sale_id, "reviewed_by": order.reviewed_by,
            "delivery_fee_requested": order.delivery_fee_requested,
            "delivery_fee": str(order.delivery_fee) if order.delivery_fee is not None else None,
            "wholesale_customer": order.wholesale_access.customer.name if order.wholesale_access else None}


class StaffOrders(APIView):
    permission_classes = [IsAuthenticated]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        current_schema()
        if not request.user.is_active or not (request.user.is_superuser or request.user.role == "ADMIN"):
            raise PermissionDenied("Admin access required.")

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        add_never_cache_headers(response)
        return response

    def get(self, request):
        status = request.query_params.get("status", "PENDING")
        if status not in ("PENDING", "APPROVED", "REJECTED", "ALL"):
            raise ValidationError("Invalid status.")
        qs = OnlineOrder.objects.select_related("wholesale_access__customer")
        if status != "ALL":
            qs = qs.filter(status=status)
        pager = PageNumberPagination()
        pager.page_size = 15
        page = pager.paginate_queryset(qs, request)
        return pager.get_paginated_response([staff_row(row) for row in page])


class ReviewDeliveryInput(serializers.Serializer):
    delivery_fee = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0.00"), default=Decimal("0.00"))


class ReviewOrder(StaffOrders):
    http_method_names = ["post", "options"]
    @transaction.atomic
    def post(self, request, order_id):
        if not isinstance(request.data, dict) or request.data.get("action") not in ("approve", "reject"):
            raise ValidationError("Choose approve or reject.")
        action = request.data["action"]
        order = get_object_or_404(OnlineOrder.objects.select_for_update(), pk=order_id)
        target = "APPROVED" if action == "approve" else "REJECTED"
        if order.status == target:
            return Response(staff_row(order))
        if order.status != "PENDING":
            raise ReviewRequired("This request has already been reviewed.")
        if action == "approve":
            fee_form = ReviewDeliveryInput(data=request.data)
            fee_form.is_valid(raise_exception=True)
            fee = fee_form.validated_data["delivery_fee"]
            config = get_object_or_404(ShopConfiguration.objects.select_for_update(), pk=1, enabled=True)
            access = None
            if order.price_type == "wholesale":
                access = WholesaleAccess.objects.select_for_update().filter(pk=order.wholesale_access_id, approved=True).first()
                if not access:
                    raise ReviewRequired("Wholesale approval was revoked.")
            lines, total = review_lines(config, order.lines, order.price_type, lock=True, existing_order=True)
            if total != order.total:
                raise ReviewRequired()
            # Explicitly unpaid. Do NOT let OrderSerializer's omitted amount_paid
            # default to a fully paid sale. Staff must verify identity/contact first.
            checkout = {"items": [{"variant": r["variant"], "quantity": r["quantity"],
                                    "price_at_sale": r["unit_price"]} for r in lines],
                        "order_type": order.price_type.upper(), "payment_method": "CASH",
                        "amount_paid": "0.00", "delivery_fee": str(fee), "payment_notes": f"Online order #{order.pk}; payment pending."}
            if access:
                checkout["customer"] = access.customer_id
            else:
                checkout.update(customer_name=order.customer_name, customer_phone=order.customer_phone)
            # Delivery address is retained on the request, never overwrites POS customer profile.
            serializer = OrderSerializer(data=checkout, context={"request": request})
            serializer.is_valid(raise_exception=True)
            sale = serializer.save(cashier=str(request.user))
            order.sale = sale
            order.delivery_fee = fee
        order.status = target
        order.reviewed_at = timezone.now()
        order.reviewed_by = str(request.user)
        order.save(update_fields=["sale", "status", "reviewed_at", "reviewed_by", "delivery_fee"])
        return Response(staff_row(order))
