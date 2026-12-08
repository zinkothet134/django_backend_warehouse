"""Exceptional full-value customer return settlements, separate from stock intake."""
from decimal import Decimal
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from .models import Order, CustomerReturn, CustomerReturnSettlement, ProductExchangeLine
from .returns import require_admin

ZERO = Decimal('0.00')
METHODS = ['CASH', 'BANK', 'KPAY', 'AYA_PAY']

class SettlementInput(serializers.Serializer):
    return_id = serializers.IntegerField(min_value=1)
    request_id = serializers.UUIDField()
    expected_debt_reduction = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=ZERO)
    expected_refund = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=ZERO)
    refund_method = serializers.ChoiceField(choices=METHODS, allow_blank=True)
    notes = serializers.CharField(max_length=2000, allow_blank=False)
    confirmed = serializers.BooleanField()


def quote(order, returned):
    allowance = returned.order_item.price_at_sale * returned.quantity
    if order.status != 'COMPLETED' or order.payment_status == 'UNVERIFIED':
        raise ValidationError('Only completed orders with verified payment records can be settled.')
    if allowance <= ZERO or allowance > order.adjusted_total:
        raise ValidationError('Return value is outside remaining order value.')
    reduction = min(order.balance_due, allowance)
    refund = allowance - reduction
    if refund > order.net_paid:
        raise ValidationError('Refund exceeds net payment received.')
    return allowance, reduction, refund


def record(s):
    return {'id':s.pk, 'return_id':s.customer_return_id, 'allowance':str(s.allowance),
            'debt_reduction':str(s.debt_reduction), 'refund_amount':str(s.refund_amount),
            'refund_method':s.refund_method, 'notes':s.notes, 'approved_by':s.approved_by,
            'created_at':s.created_at, 'request_id':str(s.request_id)}


def state(order):
    return {'original_total':str(order.total_amount), 'gross_paid':None if order.payment_status=='UNVERIFIED' else str(order.amount_paid),
            'return_allowance':str(order.return_allowance), 'refund_paid':str(order.refund_paid),
            'adjusted_total':str(order.adjusted_total), 'net_paid':None if order.payment_status=='UNVERIFIED' else str(order.net_paid),
            'balance_due':None if order.balance_due is None else str(order.balance_due), 'payment_status':order.payment_status}

class ReturnSettlements(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, order_id):
        require_admin(request)
        order = get_object_or_404(Order, pk=order_id)
        history = CustomerReturnSettlement.objects.filter(customer_return__order_item__order=order)
        available = []
        if order.status == 'COMPLETED' and order.payment_status != 'UNVERIFIED':
            qs = CustomerReturn.objects.filter(order_item__order=order, exchange_line__isnull=True, financial_settlement__isnull=True).select_related('order_item__variant__product')
            for r in qs:
                try:
                    allowance, reduction, refund = quote(order,r)
                except ValidationError:
                    continue
                v = r.order_item.variant
                available.append({'return_id':r.pk,'quantity':r.quantity,'product':v.product.name if v else 'Unknown product', 'sku':v.sku if v else '', 'allowance':str(allowance),'debt_reduction':str(reduction),'refund_amount':str(refund)})
        return Response({'order':state(order), 'available':available, 'history':[record(s) for s in history]})

    def post(self, request, order_id):
        require_admin(request)
        s = SettlementInput(data=request.data); s.is_valid(raise_exception=True); d=s.validated_data
        if not d['confirmed']:
            raise ValidationError('Confirm the exceptional settlement and any refund already physically paid.')
        try:
            with transaction.atomic():
                # Same order lock used by exchanges, physical returns and later collections.
                order=get_object_or_404(Order.objects.select_for_update(), pk=order_id)
                prior=CustomerReturnSettlement.objects.filter(request_id=d['request_id']).select_related('customer_return__order_item').first()
                if prior:
                    if (prior.customer_return.order_item.order_id,prior.customer_return_id,prior.debt_reduction,prior.refund_amount,prior.refund_method,prior.notes) != (order.pk,d['return_id'],d['expected_debt_reduction'],d['expected_refund'],d['refund_method'],d['notes']):
                        raise ValidationError('Settlement reference already used with different details.')
                    return Response({'settlement':record(prior),'order':state(order)})
                returned=get_object_or_404(CustomerReturn.objects.select_for_update(of=('self',)).select_related('order_item'),pk=d['return_id'],order_item__order=order)
                if ProductExchangeLine.objects.filter(customer_return=returned).exists() or CustomerReturnSettlement.objects.filter(customer_return=returned).exists():
                    raise ValidationError('Return already exchanged or financially settled.')
                allowance,reduction,refund=quote(order,returned)
                if (reduction,refund)!=(d['expected_debt_reduction'],d['expected_refund']):
                    raise ValidationError('Order balance changed. Review the latest settlement before proceeding.')
                if (refund > ZERO and not d['refund_method']) or (refund == ZERO and d['refund_method']):
                    raise ValidationError('Select a refund method only when a refund is required.')
                entry=CustomerReturnSettlement.objects.create(customer_return=returned,request_id=d['request_id'],allowance=allowance,debt_reduction=reduction,refund_amount=refund,refund_method=d['refund_method'],notes=d['notes'],approved_by=str(request.user))
                order.return_allowance += allowance; order.refund_paid += refund
                order.payment_status='PAID' if order.balance_due == ZERO else 'UNPAID' if order.net_paid == ZERO else 'PARTIAL'
                order.save(update_fields=['return_allowance','refund_paid','payment_status'])
                return Response({'settlement':record(entry),'order':state(order)},status=201)
        except IntegrityError:
            raise ValidationError('Conflicting settlement. Reload the ledger before retrying.')
