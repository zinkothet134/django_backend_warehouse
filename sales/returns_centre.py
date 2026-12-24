"""Admin-only, tenant-local read model for the existing return workflows."""
import re
from datetime import timedelta
from zoneinfo import ZoneInfo
from django.db import connection
from django.db.models import Q, Sum, Value, OuterRef, Subquery, IntegerField
from django.db.models.functions import Coalesce
from django.core.paginator import Paginator
from django.utils import timezone
from django_tenants.utils import get_public_schema_name
from rest_framework import serializers
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from .models import Order, CustomerReturn, ProductExchange
from purchasing.models import PurchaseOrder, SupplierReturnRequest, SupplierReturnDispatch, SupplierClaimSettlement

TABS = ('sales', 'returns', 'defective', 'exchanges', 'purchases', 'supplier_returns', 'replacements')

class Filters(serializers.Serializer):
    tab = serializers.ChoiceField(choices=TABS, default='returns')
    search = serializers.CharField(max_length=150, allow_blank=True, default='')
    sort = serializers.ChoiceField(choices=['newest', 'oldest'], default='newest')
    start = serializers.DateField(required=False)
    end = serializers.DateField(required=False)
    page = serializers.IntegerField(min_value=1, default=1)
    source = serializers.ChoiceField(choices=['WAREHOUSE', 'CUSTOMER'], default='WAREHOUSE')
    replacement_status = serializers.ChoiceField(choices=['ALL', 'OUTSTANDING', 'COMPLETED'], default='OUTSTANDING')
    def validate(self, attrs):
        if attrs.get('start') and attrs.get('end') and attrs['start'] > attrs['end']:
            raise serializers.ValidationError('Start date must not be after end date.')
        return attrs


def search_fields(query, fields, ids=()):
    result = Q()
    for field in fields:
        result |= Q(**{field + '__icontains': query})
    # Match either a numeric ID or the familiar printed reference.
    match = re.fullmatch(r'(?:(REC|RET|CR|EXC|PO|WH|SR)-?)?\s*(\d{1,18})', query, re.I)
    if match:
        n = int(match.group(2))
        prefix = (match.group(1) or '').upper()
        for field, prefixes in ids:
            if not prefix or prefix in prefixes:
                result |= Q(**{field: n})
    return result


def row(ref, at, party, product, quantity, status, order_id=None, po_id=None, **extra):
    return dict(reference=ref, date=at, party=party or '', product=product or '', quantity=quantity,
                status=status, order_id=order_id, po_id=po_id, **extra)


def ref(prefix, pk):
    return f'{prefix}-{pk:06d}'


def item_name(variant):
    return f'{variant.product.name} · {variant.sku}' if variant else 'Unknown product'


def sold_item_name(i):
    name = i.display_product_name
    if name is None:
        return 'Unknown product'
    return f'{name} · {i.variant.sku}' if i.variant_id else name


class ReturnsCentre(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        if (getattr(connection, 'schema_name', None) in (None, get_public_schema_name())
                or not user.is_active or not (user.is_superuser or getattr(user, 'role', None) == 'ADMIN')):
            raise PermissionDenied('Business administrator required.')
        f = Filters(data=request.query_params); f.is_valid(raise_exception=True); d = f.validated_data
        tab = d['tab']; q = d['search']; source = d['source']
        if tab == 'sales':
            qs = Order.objects.filter(status='COMPLETED').prefetch_related('items__variant__product')
            date = 'created_at'
            fields = ('customer_name','customer__name','customer__phone','items__variant__sku','items__product_name_at_sale','items__variant__product__name','items__variant__barcode')
            ids = [('pk', ('REC',))]
            def convert(o):
                return row(ref('REC',o.pk),o.created_at,o.customer_name, '; '.join(sold_item_name(i) for i in o.items.all()),sum(i.quantity for i in o.items.all()),o.status,order_id=o.pk)
        elif tab in ('returns','defective'):
            qs = CustomerReturn.objects.select_related('order_item__order','order_item__variant__product','supplier_item__purchase_order','exchange_line','financial_settlement')
            if tab == 'defective': qs = qs.filter(disposition='QUARANTINE',dispatched_at__isnull=True)
            date = 'created_at'
            fields = ('order_item__order__customer_name','order_item__variant__sku','order_item__product_name_at_sale','order_item__variant__product__name','order_item__variant__barcode','notes')
            ids = [('pk',('RET','CR')),('order_item__order_id',('REC',)),('supplier_item__purchase_order_id',('PO',))]
            def convert(r):
                exchanged = hasattr(r,'exchange_line')
                state = 'DISPATCHED' if r.dispatched_at else 'QUARANTINE' if r.disposition == 'QUARANTINE' else 'RESTOCK'
                return row(ref('CR',r.pk),r.created_at,r.order_item.order.customer_name,sold_item_name(r.order_item),r.quantity,state,order_id=r.order_item.order_id,po_id=r.supplier_item.purchase_order_id if r.supplier_item_id else None,reason=r.reason,exchanged=exchanged,financially_settled=hasattr(r,"financial_settlement"))
        elif tab == 'exchanges':
            qs = ProductExchange.objects.select_related('order').prefetch_related('lines')
            date = 'created_at'
            fields = ('order__customer_name','lines__replacement_sku','lines__replacement_name','lines__customer_return__order_item__variant__sku','lines__customer_return__order_item__product_name_at_sale','lines__customer_return__order_item__variant__product__name','notes')
            ids = [('pk',('EXC',)),('order_id',('REC',))]
            def convert(e):
                return row(ref('EXC',e.pk),e.created_at,e.order.customer_name,'; '.join(f'{l.replacement_name} · {l.replacement_sku}' for l in e.lines.all()),sum(l.quantity for l in e.lines.all()),'COMPLETED',order_id=e.order_id,additional_paid=str(e.additional_paid))
        elif tab == 'purchases':
            qs = PurchaseOrder.objects.filter(status='RECEIVED').select_related('supplier').prefetch_related('items__product_variant__product')
            date = 'order_date'
            fields = ('supplier__name','items__product_variant__sku','items__product_variant__product__name','items__product_variant__barcode')
            ids = [('pk',('PO',))]
            def convert(p):
                return row(ref('PO',p.pk),p.order_date,p.supplier.name,'; '.join(item_name(i.product_variant) for i in p.items.all()),sum(i.quantity for i in p.items.all()),p.status,po_id=p.pk)
        elif tab == 'supplier_returns':
            qs = SupplierReturnRequest.objects.select_related('purchase_order__supplier','purchase_order_item__product_variant__product')
            date = 'created_at'
            fields = ('purchase_order__supplier__name','purchase_order_item__product_variant__sku','purchase_order_item__product_variant__product__name','notes')
            ids = [('pk',('SR',)),('purchase_order_id',('PO',))]
            def convert(r):
                return row(ref('SR',r.pk),r.created_at,r.purchase_order.supplier.name,item_name(r.purchase_order_item.product_variant),r.quantity,r.status,po_id=r.purchase_order_id,reason=r.reason)
        else:
            if source == 'WAREHOUSE':
                qs = SupplierReturnDispatch.objects.filter(return_request__status='RETURNED').select_related('return_request__purchase_order__supplier','return_request__purchase_order_item__product_variant__product').annotate(received_qty=Coalesce(Sum('replacement_receipts__quantity'),Value(0)), settled_qty=settled_quantity('warehouse_dispatch'))
                date = 'processed_at'
                fields = ('return_request__purchase_order__supplier__name','return_request__purchase_order_item__product_variant__sku','return_request__purchase_order_item__product_variant__product__name')
                ids = [('pk',('WH',)),('return_request__purchase_order_id',('PO',)),('return_request_id',('SR',))]
                def convert(r):
                    p=r.return_request.purchase_order
                    return replacement_row('WH',r,r.processed_at,p,r.return_request.purchase_order_item.product_variant)
            else:
                qs = CustomerReturn.objects.filter(disposition='QUARANTINE',dispatched_at__isnull=False,supplier_item__isnull=False).select_related('supplier_item__purchase_order__supplier','supplier_item__product_variant__product','order_item').annotate(received_qty=Coalesce(Sum('supplier_replacement_receipts__quantity'),Value(0)), settled_qty=settled_quantity('customer_return'))
                date = 'dispatched_at'
                fields = ('supplier_item__purchase_order__supplier__name','supplier_item__product_variant__sku','supplier_item__product_variant__product__name','order_item__order__customer_name')
                ids = [('pk',('CR','RET')),('supplier_item__purchase_order_id',('PO',)),('order_item__order_id',('REC',))]
                def convert(r):
                    return replacement_row('CR',r,r.dispatched_at,r.supplier_item.purchase_order,r.supplier_item.product_variant,order_id=r.order_item.order_id)
            from django.db.models import F
            if d['replacement_status']=='OUTSTANDING': qs=qs.filter(received_qty__lt=F('quantity')-F('settled_qty'))
            elif d['replacement_status']=='COMPLETED': qs=qs.filter(received_qty__gte=F('quantity')-F('settled_qty'))
        if q: qs=qs.filter(search_fields(q,fields,ids)).distinct()
        # Interpret date filters in the shop's Myanmar calendar, regardless of server timezone.
        with timezone.override(ZoneInfo('Asia/Yangon')):
            if 'start' in d: qs=qs.filter(**{date+'__date__gte':d['start']})
            if 'end' in d: qs=qs.filter(**{date+'__date__lte':d['end']})
            direction = '-' if d['sort']=='newest' else ''
            paginator=Paginator(qs.order_by(direction+date,direction+'pk'),25)
            page=paginator.get_page(d['page'])
            results=[convert(obj) for obj in page.object_list]
        return Response(dict(count=paginator.count,page=page.number,pages=paginator.num_pages,results=results))


def settled_quantity(field):
    q=SupplierClaimSettlement.objects.filter(**{field:OuterRef('pk')}).order_by().values(field).annotate(n=Sum('quantity')).values('n')
    return Coalesce(Subquery(q, output_field=IntegerField()), Value(0))


def replacement_row(prefix,r,at,p,variant,**extra):
    received=r.received_qty
    return row(ref(prefix,r.pk),at,p.supplier.name,item_name(variant),r.quantity,
               'COMPLETED' if received+r.settled_qty>=r.quantity else 'PARTIAL' if received+r.settled_qty else 'AWAITING',
               po_id=p.pk,received=received,settled=r.settled_qty,outstanding=r.quantity-received-r.settled_qty,**extra)
