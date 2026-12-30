"""Audited sales maintenance and separate, owner-scoped held carts."""
import hashlib
import json
from decimal import Decimal
from django.db import connection, transaction
from django.db.models import Sum, F
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django_tenants.utils import get_public_schema_name
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from inventory.models import Stock
from .models import Order, OrderPayment, CustomerReturn, ProductExchange, ReceiptPrintJob, OrderActionAudit, CartDraft
from .serializers import OrderSerializer, can_override_unit_price
from .returns import require_admin
from products.models import ProductVariant


def staff(request):
    u = request.user
    if connection.schema_name == get_public_schema_name() or not u.is_active or not (u.is_superuser or getattr(u, 'role', None) in ('ADMIN','CASHIER','SALES')):
        raise PermissionDenied('Sales staff required.')


def serialize_order(order, request):
    return OrderSerializer(order, context={'request': request}).data


class EditDetails(serializers.Serializer):
    payment_due_date = serializers.DateField(allow_null=True)
    payment_notes = serializers.CharField(max_length=2000, allow_blank=True)
    reason = serializers.CharField(max_length=500)


class VoidInput(serializers.Serializer):
    reason = serializers.CharField(max_length=500)
    kind = serializers.ChoiceField(choices=['TEST','UNPAID_CANCEL'])
    confirmed = serializers.BooleanField()
    legacy_locations_confirmed = serializers.BooleanField(default=False)
    legacy_stock_ids = serializers.DictField(child=serializers.IntegerField(min_value=1),required=False,default=dict)


def restoration(order, lock=False):
    """Old sales have no captured stock row. Only a unique current row is offered,
    and an administrator must independently verify its historical provenance."""
    items = list(order.items.order_by('variant_id','id'))
    if not items or any(not i.variant_id or i.quantity <= 0 for i in items):
        raise ValidationError('Order contains missing variants or invalid quantities.')
    if len({i.variant_id for i in items}) != len(items):
        raise ValidationError('Duplicate variant lines require manual reconciliation.')
    result = []
    for i in items:
        qs = Stock.objects.filter(variant_id=i.variant_id).order_by('id')
        if lock:
            qs = qs.select_for_update()
        rows = list(qs)
        if i.deducted_stock_id:
            matches = [s for s in rows if s.pk == i.deducted_stock_id]
        else:
            matches = rows if len(rows) == 1 else []
        if len(matches) != 1 or not matches[0].location.is_active:
            raise ValidationError('Original stock location cannot be safely identified for item #%s.' % i.pk)
        s = matches[0]
        if s.quantity_on_hand + i.quantity > 2147483647:
            raise ValidationError('Stock quantity exceeds supported limit.')
        result.append((i,s))
    return result


def blockers(order):
    if order.action_audit.filter(action__in=['DEBT_PAY', 'DEBT_IN']).exists():
        raise ValidationError('Linked debt payments require financial reconciliation before voiding.')
    if order.status != 'COMPLETED':
        raise ValidationError('Only completed sales may be voided.')
    if order.payment_status == 'UNVERIFIED':
        raise ValidationError('Unverified payment history requires reconciliation.')
    if order.return_allowance or order.refund_paid or CustomerReturn.objects.filter(order_item__order=order).exists() or ProductExchange.objects.filter(order=order).exists():
        raise ValidationError('Existing returns, exchanges or financial adjustments require reconciliation.')
    paid = OrderPayment.objects.filter(order=order).aggregate(n=Sum('amount'))['n'] or Decimal('0')
    if paid != order.amount_paid:
        raise ValidationError('Payment history does not match recorded amount paid.')


class SalesOrderActions(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, order_id):
        require_admin(request)
        order = get_object_or_404(Order, pk=order_id)
        audit = list(order.action_audit.order_by('-id').values('action','reason','actor','created_at','details'))
        plan, blocked = [], ''
        try:
            blockers(order)
            if ReceiptPrintJob.objects.filter(order=order,state__in=['PENDING','PROCESSING','UNKNOWN']).exists():
                raise ValidationError('Resolve pending or uncertain print jobs first.')
            plan = [{'item_id':i.pk,'sku':s.variant.sku,'stock_id':s.pk,'location':s.location.name,'quantity':i.quantity,'legacy':not bool(i.deducted_stock_id)} for i,s in restoration(order)]
        except ValidationError as e:
            blocked = str(e.detail[0] if isinstance(e.detail,list) else e.detail)
        return Response({'order':serialize_order(order,request),'stock_plan':plan,'void_blocked':blocked,'audit':audit})

    @transaction.atomic
    def post(self, request, order_id):
        require_admin(request)
        order = get_object_or_404(Order.objects.select_for_update(),pk=order_id)
        action = request.data.get('action')
        if action == 'EDIT':
            if order.status != 'COMPLETED':
                raise ValidationError('Only completed sales can be edited.')
            if set(request.data) - {'action','payment_due_date','payment_notes','reason'}:
                raise ValidationError('Only notes and due date can be edited.')
            s=EditDetails(data=request.data);s.is_valid(raise_exception=True);d=s.validated_data
            if d['payment_due_date'] and (order.balance_due is None or order.balance_due <= 0):
                raise ValidationError('Due dates are only for verified outstanding balances.')
            before={'payment_due_date':str(order.payment_due_date or ''),'payment_notes':order.payment_notes}
            order.payment_due_date=d['payment_due_date'];order.payment_notes=d['payment_notes']
            order.save(update_fields=['payment_due_date','payment_notes'])
            after={'payment_due_date':str(order.payment_due_date or ''),'payment_notes':order.payment_notes}
            if before != after:
                OrderActionAudit.objects.create(order=order,action='EDIT',actor=str(request.user),reason=d['reason'],details={'before':before,'after':after})
            return Response(serialize_order(order,request))
        if action != 'VOID':
            raise ValidationError('Unknown order action.')
        s=VoidInput(data=request.data);s.is_valid(raise_exception=True);d=s.validated_data
        if not d['confirmed']:
            raise ValidationError('Confirm no real payment and that stock is physically available to restore.')
        if order.status == 'VOID' and order.action_audit.filter(action='VOID').exists():
            return Response(serialize_order(order,request))
        blockers(order)
        if d['kind']=='UNPAID_CANCEL' and order.amount_paid != 0:
            raise ValidationError('Paid real sales require a refund/return, not voiding.')
        # Lock all jobs before checking states so an agent cannot claim one during a void.
        jobs=list(ReceiptPrintJob.objects.select_for_update().filter(order=order).order_by('id'))
        if any(j.state in ('PENDING','PROCESSING','UNKNOWN') for j in jobs):
            raise ValidationError('Resolve pending or uncertain print jobs first.')
        plan=restoration(order,lock=True)
        legacy_ids={str(i.pk):stock.pk for i,stock in plan if not i.deducted_stock_id}
        if legacy_ids and (not d['legacy_locations_confirmed'] or d['legacy_stock_ids'] != legacy_ids):
            raise ValidationError('Independently verify original stock locations for older sales and reload the current stock plan.')
        detail=[]
        for i,stock in plan:
            Stock.objects.filter(pk=stock.pk).update(quantity_on_hand=F('quantity_on_hand')+i.quantity,last_updated=timezone.now())
            detail.append({'item_id':i.pk,'stock_id':stock.pk,'location':stock.location.name,'quantity':i.quantity,'legacy':not bool(i.deducted_stock_id)})
        OrderActionAudit.objects.create(order=order,action='VOID',actor=str(request.user),reason=d['reason'],details={'kind':d['kind'],'original_total':str(order.total_amount),'original_paid':str(order.amount_paid),'stock':detail})
        order.status='VOID';order.save(update_fields=['status'])
        return Response(serialize_order(order,request))


class DraftLine(serializers.Serializer):
    variant=serializers.IntegerField(min_value=1)
    quantity=serializers.IntegerField(min_value=1,max_value=2147483647)
    price_at_sale=serializers.DecimalField(max_digits=10,decimal_places=2,min_value=Decimal('0.01'))
    price_overridden=serializers.BooleanField(default=False)


class DraftInput(serializers.Serializer):
    delivery_fee=serializers.DecimalField(max_digits=10,decimal_places=2,min_value=Decimal("0.00"),default=Decimal("0.00"))
    items=DraftLine(many=True,allow_empty=False,max_length=500)
    customer_id=serializers.IntegerField(min_value=1,allow_null=True,default=None)
    customer_name=serializers.CharField(max_length=255,allow_blank=True,default='')
    customer_email=serializers.CharField(max_length=254,allow_blank=True,default='')
    customer_phone=serializers.CharField(max_length=20,allow_blank=True,default='')
    customer_address=serializers.CharField(max_length=2000,allow_blank=True,default='')
    order_type=serializers.ChoiceField(choices=['RETAIL','WHOLESALE'])
    payment_method=serializers.ChoiceField(choices=['CASH','BANK','KPAY','AYA_PAY'],default='CASH')
    payment_mode=serializers.ChoiceField(choices=['FULL','CUSTOM'],default='FULL')
    amount_paid_input=serializers.CharField(max_length=20,allow_blank=True,default='0')
    payment_due_date=serializers.DateField(allow_null=True,default=None)
    payment_notes=serializers.CharField(max_length=2000,allow_blank=True,default='')

    def validate(self,d):
        ids=[i['variant'] for i in d['items']]
        if len(set(ids)) != len(ids):
            raise ValidationError('Combine duplicate variants.')
        return d


def snapshot(d,request):
    if d["delivery_fee"] > 0 and not can_override_unit_price(request.user):
        raise PermissionDenied("Only a business Admin can add a delivery fee.")
    variants=ProductVariant.objects.select_related('product').prefetch_related('attribute_values__attribute').in_bulk([i['variant'] for i in d['items']])
    lines=[]
    for i in d['items']:
        v=variants.get(i['variant'])
        if not v or not v.is_active or not v.product.is_active:
            raise ValidationError('A draft item is no longer active.')
        price=v.wholesale_price if d['order_type']=='WHOLESALE' else v.retail_price
        override=i['price_overridden'] and can_override_unit_price(request.user)
        if override: price=i['price_at_sale']
        lines.append({'variant':v.pk,'quantity':i['quantity'],'price_at_sale':str(price),'price_overridden':override,'sku':v.sku,'name':v.product.name,'display_info':' - '.join(str(a.value) for a in v.attribute_values.all()) or 'Standard','retail_price':str(v.retail_price),'wholesale_price':str(v.wholesale_price)})
    return {**d,'delivery_fee':str(d['delivery_fee']),'items':lines,'payment_due_date':str(d['payment_due_date']) if d['payment_due_date'] else None}


def draft_record(obj,request):
    return {'id':str(obj.pk),'revision':obj.revision,'updated_at':obj.updated_at,'completed_order':obj.completed_order_id,'cancelled':obj.cancelled,'snapshot':obj.snapshot}


class DraftList(APIView):
    permission_classes=[IsAuthenticated]
    def get(self,request):
        staff(request)
        qs=CartDraft.objects.filter(owner_id=str(request.user.pk),completed_order__isnull=True,cancelled=False).order_by('-updated_at')
        return Response([draft_record(x,request) for x in qs[:100]])


class DraftDetail(APIView):
    permission_classes=[IsAuthenticated]
    @transaction.atomic
    def put(self,request,draft_id):
        staff(request)
        s=DraftInput(data=request.data.get('snapshot'));s.is_valid(raise_exception=True)
        data=snapshot(s.validated_data,request)
        obj,created=CartDraft.objects.get_or_create(pk=draft_id,defaults={'owner_id':str(request.user.pk),'snapshot':data})
        obj=get_object_or_404(CartDraft.objects.select_for_update(),pk=obj.pk,owner_id=str(request.user.pk))
        if obj.completed_order_id or obj.cancelled:
            return Response({'detail':'Draft already closed.','completed_order':obj.completed_order_id},status=409)
        if not created:
            # Safe retry of the identical snapshot even after a lost response.
            if obj.snapshot==data: return Response(draft_record(obj,request))
            if request.data.get('revision') != obj.revision:
                return Response({'detail':'Draft changed elsewhere. Reload before saving.'},status=409)
            obj.snapshot=data;obj.revision+=1;obj.save(update_fields=['snapshot','revision','updated_at'])
        return Response(draft_record(obj,request),status=201 if created else 200)

    @transaction.atomic
    def delete(self,request,draft_id):
        staff(request)
        obj=get_object_or_404(CartDraft.objects.select_for_update(),pk=draft_id,owner_id=str(request.user.pk))
        if obj.completed_order_id:
            return Response({'detail':'Draft already checked out.','completed_order':obj.completed_order_id},status=409)
        if not obj.cancelled and request.data.get('revision') != obj.revision:
            return Response({'detail':'Draft changed elsewhere. Reload before deleting.'},status=409)
        obj.cancelled=True;obj.save(update_fields=['cancelled','updated_at'])
        return Response(status=204)


class DraftCheckout(APIView):
    permission_classes=[IsAuthenticated]
    @transaction.atomic
    def post(self,request,draft_id):
        staff(request)
        obj=get_object_or_404(CartDraft.objects.select_for_update(),pk=draft_id,owner_id=str(request.user.pk))
        payload=request.data.get('checkout')
        if not isinstance(payload,dict): raise ValidationError('Checkout data required.')
        digest=hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        if obj.completed_order_id:
            if obj.checkout_hash != digest:
                return Response({'detail':'Draft already checked out. Do not submit again.','completed_order':obj.completed_order_id},status=409)
            return Response(serialize_order(obj.completed_order,request))
        if obj.cancelled or request.data.get('revision') != obj.revision:
            return Response({'detail':'Draft cancelled or changed elsewhere. Reload.'},status=409)
        s=OrderSerializer(data=payload,context={'request':request});s.is_valid(raise_exception=True)
        order=s.save(cashier=str(request.user))
        obj.completed_order=order;obj.checkout_hash=digest;obj.save(update_fields=['completed_order','checkout_hash','updated_at'])
        return Response(serialize_order(order,request),status=201)
