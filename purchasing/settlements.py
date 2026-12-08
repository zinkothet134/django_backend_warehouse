"""Supplier claim settlement; no stock movement or new purchase/payment."""
from decimal import Decimal
from django.db import transaction, IntegrityError
from django.db.models import Sum
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from sales.models import CustomerReturn
from .models import PurchaseOrder, SupplierReturnDispatch, SupplierReplacementReceipt, SupplierClaimSettlement, ZERO
from .replacements import require_admin

METHODS = ('CASH', 'BANK', 'KPAY', 'AYA_PAY')

class SettleClaim(serializers.Serializer):
    request_id = serializers.UUIDField()
    source_type = serializers.ChoiceField(choices=['WAREHOUSE','CUSTOMER'])
    source_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1, max_value=2147483647)
    expected_credit = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=ZERO)
    expected_refund = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=ZERO)
    refund_method = serializers.ChoiceField(choices=METHODS, allow_blank=True, default='')
    notes = serializers.CharField(max_length=1000, trim_whitespace=True)
    confirmed = serializers.BooleanField()


def record(s):
    return dict(id=s.pk, request_id=str(s.request_id), quantity=s.quantity, allowance=str(s.allowance), credit=str(s.credit), refund=str(s.refund), refund_method=s.refund_method, notes=s.notes, recorded_by=s.recorded_by, created_at=s.created_at)

class SupplierSettlements(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, po_id):
        require_admin(request.user)
        serializer = SettleClaim(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        if not d['confirmed']:
            raise ValidationError('Confirm supplier approval and actual receipt of any refund.')
        try:
            with transaction.atomic():
                order = get_object_or_404(PurchaseOrder.objects.select_for_update(), pk=po_id)
                if d['source_type']=='WAREHOUSE':
                    source = get_object_or_404(SupplierReturnDispatch.objects.select_for_update(of=('self',)), pk=d['source_id'], return_request__purchase_order=order, return_request__status='RETURNED')
                    item = source.return_request.purchase_order_item
                    match = dict(warehouse_dispatch=source, customer_return=None)
                else:
                    source = get_object_or_404(CustomerReturn.objects.select_for_update(of=('self',)), pk=d['source_id'], supplier_item__purchase_order=order, disposition='QUARANTINE', dispatched_at__isnull=False)
                    item = source.supplier_item
                    match = dict(warehouse_dispatch=None, customer_return=source)
                previous = SupplierClaimSettlement.objects.filter(request_id=d['request_id']).first()
                if previous:
                    if (previous.purchase_order_id != order.pk or previous.warehouse_dispatch_id != (source.pk if d['source_type']=='WAREHOUSE' else None) or previous.customer_return_id != (source.pk if d['source_type']=='CUSTOMER' else None) or previous.quantity!=d['quantity'] or previous.credit!=d['expected_credit'] or previous.refund!=d['expected_refund'] or previous.refund_method!=d['refund_method'] or previous.notes!=d['notes']):
                        raise ValidationError('Reference already used with different details.')
                    return Response(record(previous))
                if order.status!='RECEIVED' or not order.payment_tracking_verified:
                    raise ValidationError('Received purchase order and verified payment history required.')
                received = SupplierReplacementReceipt.objects.filter(**match).aggregate(n=Sum('quantity'))['n'] or 0
                settled = SupplierClaimSettlement.objects.filter(**match).aggregate(n=Sum('quantity'))['n'] or 0
                if d['quantity']+received+settled>source.quantity:
                    raise ValidationError('Quantity exceeds outstanding claim.')
                allowance = item.unit_cost*d['quantity']
                if order.net_paid < ZERO or order.net_paid > order.adjusted_total or allowance<=ZERO or allowance>order.adjusted_total:
                    raise ValidationError('Invalid claim value; review purchase history.')
                credit = min(order.balance_due,allowance)
                refund = allowance-credit
                if refund > order.net_paid:
                    raise ValidationError('Refund exceeds verified net payments.')
                if credit!=d['expected_credit'] or refund!=d['expected_refund']:
                    raise ValidationError('Settlement quote changed. Review actual payments before retrying.')
                if bool(refund) != bool(d['refund_method']):
                    raise ValidationError('Refund method is required only when money has actually been received.')
                s = SupplierClaimSettlement.objects.create(purchase_order=order, **match, request_id=d['request_id'], quantity=d['quantity'], allowance=allowance, credit=credit, refund=refund, refund_method=d['refund_method'], notes=d['notes'], recorded_by=str(request.user))
                return Response(record(s),status=201)
        except IntegrityError:
            raise ValidationError('Conflicting settlement. Check history and retry the same reference.')
