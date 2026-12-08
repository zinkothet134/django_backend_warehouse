"""Tenant-local, admin-only physical returns. No financial settlement."""
from django.db import transaction, connection, IntegrityError
from django.db.models import Sum, F
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django_tenants.utils import get_public_schema_name
from rest_framework import serializers
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from inventory.models import Stock, WarehouseLocation
from purchasing.models import PurchaseOrder, PurchaseOrderItem, SupplierReturnRequest
from .models import Order, OrderItem, CustomerReturn


def require_admin(request):
    user = request.user
    if connection.schema_name == get_public_schema_name() or not user.is_active or not (user.is_superuser or getattr(user, "role", None) == "ADMIN"):
        raise PermissionDenied("Business administrator required.")


class Intake(serializers.Serializer):
    order_item = serializers.IntegerField(min_value=1)
    request_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1, max_value=2147483647)
    reason = serializers.ChoiceField(choices=["DEFECTIVE", "WRONG_SIZE", "WRONG_PRODUCT", "OTHER"])
    disposition = serializers.ChoiceField(choices=["QUARANTINE", "RESTOCK"])
    location = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    notes = serializers.CharField(max_length=2000, allow_blank=True, default="")
    confirmed = serializers.BooleanField()


class Dispatch(serializers.Serializer):
    supplier_item = serializers.IntegerField(min_value=1)
    notes = serializers.CharField(max_length=2000, allow_blank=True, default="")
    confirmed = serializers.BooleanField()


def record(r):
    item = r.order_item
    return {"id": r.pk, "order_item": item.pk, "quantity": r.quantity, "reason": r.reason,
            "disposition": r.disposition, "notes": r.notes, "location": r.location_id,
            "created_at": r.created_at, "received_by": r.received_by,
            "supplier_item": r.supplier_item_id, "dispatched_at": r.dispatched_at,
            "financially_settled": hasattr(r, "financial_settlement"), "dispatch_notes": r.dispatch_notes, "estimated_sale_value": str(item.price_at_sale * r.quantity)}


class CustomerReturns(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, order_id):
        require_admin(request)
        order = get_object_or_404(Order, pk=order_id)
        return Response([record(r) for r in CustomerReturn.objects.filter(order_item__order=order).select_related("order_item")])

    def post(self, request, order_id):
        require_admin(request)
        s = Intake(data=request.data); s.is_valid(raise_exception=True); d = s.validated_data
        if not d["confirmed"]:
            raise ValidationError("Confirm physical receipt and inspection.")
        try:
            with transaction.atomic():
                order = get_object_or_404(Order.objects.select_for_update(), pk=order_id)
                prior = CustomerReturn.objects.filter(request_id=d["request_id"]).first()
                if prior:
                    if (prior.order_item_id, prior.quantity, prior.reason, prior.disposition, prior.location_id, prior.notes) != (d["order_item"], d["quantity"], d["reason"], d["disposition"], d.get("location"), d["notes"]) or prior.order_item.order_id != order.pk:
                        raise ValidationError("Return reference already used with different details.")
                    return Response(record(prior))
                if order.status != "COMPLETED":
                    raise ValidationError("Only completed sales can receive returns.")
                item = get_object_or_404(OrderItem.objects.select_for_update(), pk=d["order_item"], order=order)
                already = CustomerReturn.objects.filter(order_item=item).aggregate(n=Sum("quantity"))["n"] or 0
                if already + d["quantity"] > item.quantity:
                    raise ValidationError("Return quantity exceeds remaining sold quantity.")
                if d["disposition"] == "RESTOCK":
                    if d["reason"] == "DEFECTIVE" or not item.variant_id:
                        raise ValidationError("Defective or unidentified goods cannot be restocked.")
                    location = get_object_or_404(WarehouseLocation, pk=d.get("location"), is_active=True)
                    stock, _ = Stock.objects.get_or_create(variant_id=item.variant_id, location=location)
                    Stock.objects.filter(pk=stock.pk).update(quantity_on_hand=F("quantity_on_hand") + d["quantity"], last_updated=timezone.now())
                elif d.get("location") is not None:
                    raise ValidationError("Quarantine does not use saleable stock locations.")
                r = CustomerReturn.objects.create(order_item=item, request_id=d["request_id"], quantity=d["quantity"], reason=d["reason"], disposition=d["disposition"], location_id=d.get("location"), notes=d["notes"], received_by=str(request.user))
                return Response(record(r), status=201)
        except IntegrityError:
            raise ValidationError("Conflicting return reference; refresh history before retrying.")


class DispatchCustomerReturn(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, order_id, return_id):
        """Read-only candidates; POST revalidates under the purchase order lock."""
        require_admin(request)
        r = get_object_or_404(CustomerReturn.objects.select_related("order_item"),
                              pk=return_id, order_item__order_id=order_id)
        if r.dispatched_at:
            raise ValidationError("Already dispatched; refresh return history.")
        if r.disposition != "QUARANTINE" or not r.order_item.variant_id:
            raise ValidationError("Requires quarantined goods with an identified variant.")
        candidates = list(PurchaseOrderItem.objects.filter(
            purchase_order__status="RECEIVED",
            product_variant_id=r.order_item.variant_id,
        ).select_related("purchase_order__supplier", "product_variant")
          .order_by("-purchase_order__order_date", "-pk"))
        ids = [p.pk for p in candidates]
        warehouse = dict(SupplierReturnRequest.objects.filter(
            purchase_order_item_id__in=ids, status__in=["REQUESTED", "RETURNED"]
        ).order_by().values("purchase_order_item_id").annotate(n=Sum("quantity"))
          .values_list("purchase_order_item_id", "n"))
        customer = dict(CustomerReturn.objects.filter(
            supplier_item_id__in=ids, dispatched_at__isnull=False
        ).order_by().values("supplier_item_id").annotate(n=Sum("quantity"))
          .values_list("supplier_item_id", "n"))
        options = []
        for item in candidates:
            remaining = max(0, item.quantity - (warehouse.get(item.pk) or 0)
                            - (customer.get(item.pk) or 0))
            options.append({"id": item.pk, "purchase_order_id": item.purchase_order_id,
                            "supplier_name": item.purchase_order.supplier.name,
                            "order_date": item.purchase_order.order_date,
                            "sku": item.product_variant.sku,
                            "purchased_quantity": item.quantity,
                            "remaining_quantity": remaining,
                            "eligible": remaining >= r.quantity})
        return Response({"required_quantity": r.quantity, "options": options})

    def post(self, request, order_id, return_id):
        require_admin(request)
        s = Dispatch(data=request.data); s.is_valid(raise_exception=True); d = s.validated_data
        if not d["confirmed"]:
            raise ValidationError("Confirm original supplier and physical dispatch.")
        with transaction.atomic():
            # Lock PO before checking combined supplier quantities; same lock as purchasing returns.
            po_item = get_object_or_404(PurchaseOrderItem, pk=d["supplier_item"])
            po = get_object_or_404(PurchaseOrder.objects.select_for_update(), pk=po_item.purchase_order_id)
            r = get_object_or_404(CustomerReturn.objects.select_for_update(), pk=return_id, order_item__order_id=order_id)
            if r.dispatched_at:
                if r.supplier_item_id == po_item.pk and r.dispatch_notes == d["notes"]:
                    return Response(record(r))
                raise ValidationError("Already dispatched; cannot change supplier.")
            if r.disposition != "QUARANTINE" or po.status != "RECEIVED" or not r.order_item.variant_id or r.order_item.variant_id != po_item.product_variant_id:
                raise ValidationError("Requires quarantined goods and a received PO item for the same variant.")
            used = SupplierReturnRequest.objects.filter(purchase_order_item=po_item, status__in=["REQUESTED", "RETURNED"]).aggregate(n=Sum("quantity"))["n"] or 0
            used += CustomerReturn.objects.filter(supplier_item=po_item, dispatched_at__isnull=False).aggregate(n=Sum("quantity"))["n"] or 0
            if used + r.quantity > po_item.quantity:
                raise ValidationError("Combined supplier returns exceed purchased quantity.")
            r.supplier_item = po_item; r.dispatched_at = timezone.now(); r.dispatched_by = str(request.user); r.dispatch_notes = d["notes"]
            r.save(update_fields=["supplier_item", "dispatched_at", "dispatched_by", "dispatch_notes"])
            return Response(record(r))
