"""Tenant-local read-only return analytics. No financial or inventory writes."""
from zoneinfo import ZoneInfo
from django.db import connection
from django.db.models import Sum, F, DecimalField, ExpressionWrapper
from django.db.models.functions import TruncMonth
from django.utils import timezone
from django_tenants.utils import get_public_schema_name
from rest_framework import serializers
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from purchasing.models import SupplierOpeningBalanceEntry, SupplierPayment, PurchaseOrderItem, SupplierReturnDispatch, SupplierReplacementReceipt, SupplierClaimSettlement
from .models import Order, OrderItem, OrderPayment, CustomerReturn, ProductExchange, ProductExchangeLine, CustomerReturnSettlement, OpeningBalanceEntry


class AnalyticsFilters(serializers.Serializer):
    start = serializers.DateField(required=False)
    end = serializers.DateField(required=False)

    def validate(self, data):
        if data.get('start') and data.get('end') and data['start'] > data['end']:
            raise serializers.ValidationError('Start date must not be after end date.')
        return data


def within(qs, field, dates):
    if 'start' in dates:
        qs = qs.filter(**{field + '__date__gte': dates['start']})
    if 'end' in dates:
        qs = qs.filter(**{field + '__date__lte': dates['end']})
    return qs


def total(qs, field='quantity'):
    return qs.aggregate(n=Sum(field))['n'] or 0


def percent(n, d):
    return round(n * 100 / d, 2) if d else None


def finish(row):
    row['outstanding'] = row['dispatched'] - row['received'] - row['settled']
    row['defect_ratio'] = percent(row['defects'], row['purchased'])
    row['recovery_rate'] = percent(row['received'], row['dispatched'])
    return row


def supplier_cohort(dates):
    # Received POs selected by original order date (not receipt date, which is absent).
    items = within(PurchaseOrderItem.objects.filter(purchase_order__status='RECEIVED'), 'purchase_order__order_date', dates)
    suppliers = {}
    for r in items.order_by().values('purchase_order__supplier_id', 'purchase_order__supplier__name').annotate(n=Sum('quantity')):
        sid = r['purchase_order__supplier_id']
        suppliers[sid] = dict(id=sid, name=r['purchase_order__supplier__name'], purchased=r['n'], defects=0, dispatched=0, received=0, settled=0)
    wh = SupplierReturnDispatch.objects.filter(return_request__status='RETURNED', return_request__purchase_order_item__in=items)
    cr = CustomerReturn.objects.filter(disposition='QUARANTINE', dispatched_at__isnull=False, supplier_item__in=items)
    def add(qs, supplier_field, key):
        for r in qs.order_by().values(supplier_field).annotate(n=Sum('quantity')):
            if r[supplier_field] in suppliers:
                suppliers[r[supplier_field]][key] += r['n']
    # Independent aggregations avoid multiplying dispatch quantities by receipt count.
    wfield = 'return_request__purchase_order_item__purchase_order__supplier_id'
    cfield = 'supplier_item__purchase_order__supplier_id'
    add(wh, wfield, 'dispatched')
    add(cr, cfield, 'dispatched')
    add(wh.filter(return_request__reason='DAMAGED'), wfield, 'defects')
    add(cr.filter(reason='DEFECTIVE'), cfield, 'defects')
    receipts = SupplierReplacementReceipt.objects.all()
    add(receipts.filter(warehouse_dispatch__in=wh), 'warehouse_dispatch__' + wfield, 'received')
    add(receipts.filter(customer_return__in=cr), 'customer_return__' + cfield, 'received')
    claims=SupplierClaimSettlement.objects.all()
    add(claims.filter(warehouse_dispatch__in=wh), 'warehouse_dispatch__'+wfield, 'settled')
    add(claims.filter(customer_return__in=cr), 'customer_return__'+cfield, 'settled')
    rows = [finish(r) for r in suppliers.values()]
    summary = finish({k: sum(r[k] for r in rows) for k in ('purchased','defects','dispatched','received','settled')})
    return summary, sorted(rows, key=lambda r: (-r['outstanding'], -r['defects'], r['id']))


def grouped_defects(qs, fields, labels):
    output = []
    for r in qs.order_by().values(*fields).annotate(quantity=Sum('quantity')).order_by('-quantity', *fields):
        output.append({**{label:r[field] for label,field in zip(labels,fields)}, 'quantity':r['quantity']})
    return output


def extended_financials(dates):
    """Activity-date reconciliation, not a full inventory valuation or accounting ledger."""
    def extended(qs, price):
        return qs.aggregate(n=Sum(ExpressionWrapper(F('quantity') * F(price), output_field=DecimalField(max_digits=24, decimal_places=2))))['n'] or 0
    sales = within(Order.objects.filter(status='COMPLETED'), 'created_at', dates)
    items = OrderItem.objects.filter(order__in=sales)
    exchanges = within(ProductExchange.objects.all(), 'created_at', dates)
    settlements = within(CustomerReturnSettlement.objects.all(), 'created_at', dates)
    claims = within(SupplierClaimSettlement.objects.all(), 'created_at', dates)
    returned = within(CustomerReturn.objects.filter(disposition='RESTOCK'), 'created_at', dates)
    delivery_fees = total(sales,'delivery_fee')
    gross = total(sales,'total_amount') - delivery_fees
    extra = total(exchanges,'additional_paid')
    cheaper = total(exchanges,'debt_reduction') + total(exchanges,'refund_amount')
    allowances = total(settlements,'allowance')
    net_sales = gross + extra - cheaper - allowances
    sold_cost = extended(items,'cost_at_sale')
    restock_cost = extended(returned,'order_item__cost_at_sale')
    replacement_cost = extended(ProductExchangeLine.objects.filter(exchange__in=exchanges),'replacement_unit_cost')
    net_cost = sold_cost - restock_cost + replacement_cost
    customer_receipts = total(within(OrderPayment.objects.filter(order__status='COMPLETED',order__payment_status__in=['UNPAID','PARTIAL','PAID']), 'created_at', dates),'amount')
    opening_receipts = -total(within(OpeningBalanceEntry.objects.filter(kind='PAYMENT'), 'created_at', dates), 'delta')
    customer_receipts += opening_receipts
    customer_refunds = total(settlements,'refund_amount') + total(exchanges,'refund_amount')
    # Opening records are reconciliation entries, not cash actually paid in this period.
    supplier_payments = SupplierPayment.objects.filter(is_opening_record=False,purchase_order__payment_tracking_verified=True)
    if 'start' in dates: supplier_payments = supplier_payments.filter(paid_on__gte=dates['start'])
    if 'end' in dates: supplier_payments = supplier_payments.filter(paid_on__lte=dates['end'])
    supplier_opening_payments = SupplierOpeningBalanceEntry.objects.filter(kind='PAYMENT')
    if 'start' in dates: supplier_opening_payments = supplier_opening_payments.filter(as_of__gte=dates['start'])
    if 'end' in dates: supplier_opening_payments = supplier_opening_payments.filter(as_of__lte=dates['end'])
    opening_supplier_paid = -total(supplier_opening_payments, 'delta')
    supplier_paid = total(supplier_payments,'amount') + opening_supplier_paid
    supplier_refunds = total(claims,'refund')
    received_po_items = within(PurchaseOrderItem.objects.filter(purchase_order__status='RECEIVED'), 'purchase_order__order_date', dates)
    purchases = extended(received_po_items,'unit_cost')
    supplier_allowance = total(claims,'allowance')
    # Only gross margin before supplier recoveries, warehouse losses and overhead.
    result = dict(gross_sales=gross, delivery_fees=delivery_fees, upgrade_payments=extra, cheaper_exchange_allowances=cheaper,
        exceptional_return_allowances=allowances, net_sales=net_sales, original_sales_cost=sold_cost,
        resalable_return_cost=restock_cost, replacement_cost=replacement_cost, estimated_customer_stock_cost=net_cost,
        estimated_margin_before_supplier_recovery=net_sales-net_cost, customer_payment_receipts=customer_receipts, opening_balance_receipts=opening_receipts,
        customer_refunds=customer_refunds, customer_net_receipts=customer_receipts+extra-customer_refunds,
        supplier_payments=supplier_paid, supplier_opening_balance_payments=opening_supplier_paid, supplier_refunds=supplier_refunds,
        recorded_trade_cash_flow=customer_receipts+extra-customer_refunds-supplier_paid+supplier_refunds,
        received_po_value_by_order_date=purchases, supplier_allowances=supplier_allowance,
        purchase_activity_less_supplier_allowances=purchases-supplier_allowance,
        cheaper_exchange_debt_reduction=total(exchanges,'debt_reduction'), cheaper_exchange_refunds=total(exchanges,'refund_amount'))
    return {**{k:str(v) for k,v in result.items()}, 'unverified_sales_count':sales.filter(payment_status='UNVERIFIED').count(),
        'zero_cost_sale_lines':items.filter(cost_at_sale=0).count()}


class ReturnsAnalytics(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        if (getattr(connection,'schema_name',None) in (None,get_public_schema_name()) or not user.is_active
                or not (user.is_superuser or getattr(user,'role',None)=='ADMIN')):
            raise PermissionDenied('Business administrator required.')
        filters = AnalyticsFilters(data=request.query_params)
        filters.is_valid(raise_exception=True)
        dates = filters.validated_data
        with timezone.override(ZoneInfo('Asia/Yangon')):
            cohort, suppliers = supplier_cohort(dates)
            financial = extended_financials(dates)
            returns = within(CustomerReturn.objects.all(), 'created_at', dates)
            defects = returns.filter(reason='DEFECTIVE')
            exchanges = within(ProductExchange.objects.all(), 'created_at', dates)
            summary = dict(returned=total(returns), defective=total(defects),
                           unlinked_defective=total(defects.filter(supplier_item__isnull=True)),
                           exchanges=exchanges.count(), additional_paid=str(total(exchanges,'additional_paid')))
            settlements = within(CustomerReturnSettlement.objects.all(), 'created_at', dates)
            summary.update(settlements=settlements.count(), return_allowance=str(total(settlements,'allowance')), debt_reduction=str(total(settlements,'debt_reduction')), refunds_paid=str(total(settlements,'refund_amount')))
            claims=within(SupplierClaimSettlement.objects.all(), 'created_at', dates)
            summary.update(supplier_settled_pairs=total(claims), supplier_allowance=str(total(claims,'allowance')), supplier_credit=str(total(claims,'credit')), supplier_refund=str(total(claims,'refund')))
            # Current quarantine is a snapshot, independent of the activity date filters.
            held = CustomerReturn.objects.filter(disposition='QUARANTINE',dispatched_at__isnull=True)
            summary['quarantined_now'] = total(held)
            summary['defective_quarantined_now'] = total(held.filter(reason='DEFECTIVE'))
            products = grouped_defects(defects,
                ['order_item__variant__product_id','order_item__variant__product__name'], ['id','name'])
            brands = grouped_defects(defects,
                ['order_item__variant__product__brand_id','order_item__variant__product__brand__name'], ['id','name'])
            variants = grouped_defects(defects,
                ['order_item__variant_id','order_item__variant__sku','order_item__variant__product__name'], ['id','sku','name'])
            monthly = list(returns.order_by().annotate(month=TruncMonth('created_at',tzinfo=ZoneInfo('Asia/Yangon')))
                .values('month').annotate(returned=Sum('quantity')).order_by('month'))
            monthly_def = {r['month']:r['n'] for r in defects.order_by().annotate(month=TruncMonth('created_at',tzinfo=ZoneInfo('Asia/Yangon'))).values('month').annotate(n=Sum('quantity'))}
            months = [dict(month=r['month'].strftime('%Y-%m'), returned=r['returned'], defective=monthly_def.get(r['month'],0)) for r in monthly]
        return Response(dict(cohort=cohort, suppliers=suppliers, activity=summary, financial=financial,
            products=products[:50], product_count=len(products), brands=brands[:50], brand_count=len(brands),
            variants=variants[:50], variant_count=len(variants), months=months[-24:], month_count=len(months)))
