"""Record physically received supplier replacements against audited dispatches.

All quantities are tenant-local. No changes to payments, costs or original sales.
"""
from django.db import connection, transaction, IntegrityError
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
from sales.models import CustomerReturn
from .models import PurchaseOrder, SupplierReturnDispatch, SupplierReplacementReceipt, SupplierClaimSettlement

MAX_QTY = 2147483647


def require_admin(user):
    if (getattr(connection, "schema_name", None) in (None, get_public_schema_name())
            or not user.is_authenticated or not user.is_active
            or not (user.is_superuser or getattr(user, "role", None) == "ADMIN")):
        raise PermissionDenied("Business administrator required.")


class ReceiveReplacement(serializers.Serializer):
    request_id = serializers.UUIDField()
    source_type = serializers.ChoiceField(choices=["WAREHOUSE", "CUSTOMER"])
    source_id = serializers.IntegerField(min_value=1)
    location = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1, max_value=MAX_QTY)
    notes = serializers.CharField(max_length=2000, allow_blank=True, default="")
    confirmed = serializers.BooleanField()


def receipt_record(receipt):
    return {"id": receipt.pk, "request_id": str(receipt.request_id),
            "quantity": receipt.quantity, "location": receipt.location_id,
            "location_name": receipt.location.name, "received_at": receipt.received_at,
            "received_by": receipt.received_by, "notes": receipt.notes}


def source_record(kind, source, item, quantity, receipt_list, dispatched_at, settlements):
    from .settlements import record
    settled = sum(s.quantity for s in settlements)
    received = sum(r.quantity for r in receipt_list)
    return {"source_type": kind, "source_id": source.pk,
            "reference": ("WH-" if kind == "WAREHOUSE" else "CR-") + str(source.pk).zfill(6),
            "purchase_item": item.pk, "sku": item.product_variant.sku,
            "product_name": item.product_variant.product.name, "dispatched_at": dispatched_at,
            "quantity_dispatched": quantity, "quantity_received": received,
            "quantity_outstanding": quantity - received - settled,
            "quantity_settled": settled, "unit_cost": str(item.unit_cost), "settlements": [record(s) for s in settlements],
            "status": "COMPLETED" if received + settled == quantity else "PARTIAL" if received + settled else "AWAITING",
            "receipts": [receipt_record(r) for r in receipt_list]}


class SupplierReplacements(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, po_id):
        require_admin(request.user)
        order = get_object_or_404(PurchaseOrder, pk=po_id)
        warehouse = SupplierReturnDispatch.objects.filter(
            return_request__purchase_order=order, return_request__status="RETURNED",
        ).select_related("return_request__purchase_order_item__product_variant__product").prefetch_related("replacement_receipts__location", "claim_settlements")
        customer = CustomerReturn.objects.filter(
            supplier_item__purchase_order=order, disposition="QUARANTINE", dispatched_at__isnull=False,
        ).select_related("supplier_item__product_variant__product").prefetch_related("supplier_replacement_receipts__location", "supplier_claim_settlements")
        sources = [source_record("WAREHOUSE", d, d.return_request.purchase_order_item,
                                 d.quantity, list(d.replacement_receipts.all()), d.processed_at, list(d.claim_settlements.all())) for d in warehouse]
        sources += [source_record("CUSTOMER", r, r.supplier_item, r.quantity,
                                  list(r.supplier_replacement_receipts.all()), r.dispatched_at, list(r.supplier_claim_settlements.all())) for r in customer]
        sources.sort(key=lambda s: s["dispatched_at"], reverse=True)
        return Response({"sources": sources, "locations": list(WarehouseLocation.objects.filter(is_active=True).order_by("name", "pk").values("id", "name", "zone")),
                         "finance": {"verified": order.payment_tracking_verified, "balance_due": str(order.balance_due) if order.balance_due is not None else None, "adjusted_total": str(order.adjusted_total)},
                         "summary": {"settled": sum(s["quantity_settled"] for s in sources), "dispatched": sum(s["quantity_dispatched"] for s in sources),
                                     "received": sum(s["quantity_received"] for s in sources),
                                     "outstanding": sum(s["quantity_outstanding"] for s in sources)}})

    def post(self, request, po_id):
        require_admin(request.user)
        serializer = ReceiveReplacement(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        if not d["confirmed"]:
            raise ValidationError("Confirm physical receipt, exact SKU and saleable condition.")
        try:
            with transaction.atomic():
                # Same parent lock as both existing supplier-dispatch paths.
                order = get_object_or_404(PurchaseOrder.objects.select_for_update(), pk=po_id)
                if d["source_type"] == "WAREHOUSE":
                    source = get_object_or_404(SupplierReturnDispatch.objects.select_for_update(of=("self",)),
                                               pk=d["source_id"], return_request__purchase_order=order,
                                               return_request__status="RETURNED")
                    item = source.return_request.purchase_order_item
                    match = {"warehouse_dispatch": source, "customer_return": None}
                else:
                    source = get_object_or_404(CustomerReturn.objects.select_for_update(of=("self",)),
                                               pk=d["source_id"], supplier_item__purchase_order=order,
                                               disposition="QUARANTINE", dispatched_at__isnull=False)
                    item = source.supplier_item
                    match = {"warehouse_dispatch": None, "customer_return": source}
                prior = SupplierReplacementReceipt.objects.filter(request_id=d["request_id"]).first()
                if prior:
                    if (prior.warehouse_dispatch_id != (source.pk if d["source_type"] == "WAREHOUSE" else None)
                            or prior.customer_return_id != (source.pk if d["source_type"] == "CUSTOMER" else None)
                            or prior.quantity != d["quantity"] or prior.location_id != d["location"] or prior.notes != d["notes"]):
                        raise ValidationError("Replacement reference already used with different details.")
                    return Response(receipt_record(prior))
                if order.status != "RECEIVED":
                    raise ValidationError("A received purchase order is required.")
                already = SupplierReplacementReceipt.objects.filter(**match).aggregate(n=Sum("quantity"))["n"] or 0
                settled = SupplierClaimSettlement.objects.filter(**match).aggregate(n=Sum("quantity"))["n"] or 0
                if already + settled + d["quantity"] > source.quantity:
                    raise ValidationError("Replacement quantity exceeds the outstanding dispatched quantity.")
                variant = item.product_variant
                if not variant.is_active or not variant.product.is_active:
                    raise ValidationError("Replacement SKU is inactive. Review the catalog before receiving it.")
                location = get_object_or_404(WarehouseLocation.objects.select_for_update(), pk=d["location"], is_active=True)
                stock, _ = Stock.objects.get_or_create(variant=variant, location=location)
                changed = Stock.objects.filter(pk=stock.pk, quantity_on_hand__lte=MAX_QTY - d["quantity"]).update(
                    quantity_on_hand=F("quantity_on_hand") + d["quantity"], last_updated=timezone.now())
                if changed != 1:
                    raise ValidationError("Stock quantity exceeds supported limits.")
                receipt = SupplierReplacementReceipt.objects.create(**match, request_id=d["request_id"],
                    variant=variant, location=location, quantity=d["quantity"], notes=d["notes"], received_by=str(request.user))
                return Response(receipt_record(receipt), status=201)
        except IntegrityError:
            raise ValidationError("Conflicting replacement reference or stock update. Refresh and retry with the same reference.")
