"""Full PO receiving. No payment changes, no implicit receipt for legacy POs."""
from collections import defaultdict

from django.db import transaction
from django.db.models import F
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from inventory.models import Stock, WarehouseLocation
from .models import PurchaseOrder, PurchaseOrderReceipt
from .replacements import require_admin


class ReceiptInput(serializers.Serializer):
    location = serializers.IntegerField(min_value=1)
    mode = serializers.ChoiceField(choices=['ADD_STOCK', 'ALREADY_STOCKED'])
    confirmed = serializers.BooleanField()
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True)

    def validate(self, attrs):
        if not attrs['confirmed']:
            raise serializers.ValidationError('Confirm that the full purchase order was physically received and inspected.')
        if attrs['mode'] == 'ALREADY_STOCKED' and not attrs.get('notes', '').strip():
            raise serializers.ValidationError({'notes': 'Provide the original stock-entry reference or reconciliation explanation.'})
        return attrs


def receipt_data(receipt):
    return {
        'id': receipt.pk, 'purchase_order': receipt.purchase_order_id,
        'location': receipt.location_id, 'location_name': receipt.location.name,
        'mode': receipt.mode, 'items': receipt.items_snapshot,
        'notes': receipt.notes, 'recorded_by': receipt.recorded_by,
        'received_at': receipt.received_at,
    }


class PurchaseOrderReceiving(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, po_id):
        require_admin(request.user)
        order = get_object_or_404(PurchaseOrder, pk=po_id)
        receipt = PurchaseOrderReceipt.objects.filter(purchase_order=order).select_related('location').first()
        return Response({'status': order.status, 'receipt': receipt_data(receipt) if receipt else None})

    @transaction.atomic
    def post(self, request, po_id):
        require_admin(request.user)
        data = ReceiptInput(data=request.data)
        data.is_valid(raise_exception=True)
        attrs = data.validated_data
        order = get_object_or_404(PurchaseOrder.objects.select_for_update(), pk=po_id)
        previous = PurchaseOrderReceipt.objects.filter(purchase_order=order).select_related('location').first()
        if previous:
            if (order.status == 'RECEIVED' and previous.mode == attrs['mode']
                    and previous.location_id == attrs['location']
                    and previous.notes == attrs.get('notes', '')):
                return Response(receipt_data(previous), status=200)
            return Response({'detail': 'This PO has already been received. Check receipt history.'}, status=409)
        if order.status not in ('DRAFT', 'ORDERED'):
            raise ValidationError({'detail': 'Only draft or ordered POs can be received. Existing received POs must not be received again.'})
        location = WarehouseLocation.objects.select_for_update().filter(pk=attrs['location'], is_active=True).first()
        if location is None:
            raise ValidationError({'location': 'Choose an active warehouse.'})
        items = list(order.items.select_related('product_variant__product').order_by('pk'))
        if not items or any(item.quantity <= 0 for item in items):
            raise ValidationError({'detail': 'The PO must contain positive quantities.'})
        if any(not item.product_variant.is_active or not item.product_variant.product.is_active for item in items):
            raise ValidationError({'detail': 'The PO contains an inactive product.'})
        totals = defaultdict(int)
        snapshot = []
        for item in items:
            totals[item.product_variant_id] += item.quantity
            snapshot.append({'item_id': item.pk, 'variant_id': item.product_variant_id,
                             'sku': item.product_variant.sku, 'quantity': item.quantity,
                             'unit_cost': str(item.unit_cost)})
        if attrs['mode'] == 'ADD_STOCK':
            for variant_id, qty in sorted(totals.items()):
                stock, _ = Stock.objects.get_or_create(variant_id=variant_id, location=location)
                Stock.objects.filter(pk=stock.pk).update(
                    quantity_on_hand=F('quantity_on_hand') + qty,
                    last_updated=timezone.now(),
                )
        # ALREADY_STOCKED never writes stock: historical goods may already be sold.
        receipt = PurchaseOrderReceipt.objects.create(
            purchase_order=order, location=location, mode=attrs['mode'],
            items_snapshot=snapshot, notes=attrs.get('notes', ''),
            recorded_by=str(request.user.get_username())[:255],
        )
        order.status = 'RECEIVED'
        order.save(update_fields=['status'])
        return Response(receipt_data(receipt), status=201)
