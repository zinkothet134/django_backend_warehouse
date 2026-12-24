"""Server-authored, immutable print snapshots; no inventory/payment writes."""
from django.db import transaction, IntegrityError
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from .printing import tenant_only, job_status
from .models import CustomerReturn, ProductExchange, ReceiptPrinter, ReceiptPrintJob
from purchasing.models import SupplierReturnDispatch, SupplierReplacementReceipt

KINDS = ('customer-return', 'exchange', 'warehouse-dispatch', 'customer-dispatch', 'supplier-receipt')

def ref(prefix, pk):
    return f'{prefix}-{pk:06d}'

def pair(en, my, value):
    return {'en': en, 'my': my, 'value': str(value or '—')}

def item(variant, quantity, **extra):
    return dict(name=variant.product.name if variant else 'Unknown product', sku=variant.sku if variant else '—', quantity=quantity, **extra)

def document(title, title_my, reference, at, fields, sections, notes='', amounts=None):
    return dict(title=title, title_my=title_my, reference=reference, created_at=at.isoformat(), fields=fields, sections=sections, notes=notes, amounts=amounts or [])

def section(en, my, items):
    return dict(en=en, my=my, items=items)

def return_info(r):
    line = item(r.order_item.variant, r.quantity, reason=r.reason, disposition=r.disposition)
    if r.order_item.display_product_name is not None:
        line['name'] = r.order_item.display_product_name
    return line

def _build_snapshot_without_branding(kind, pk):
    if kind in ('customer-return','customer-dispatch'):
        qs=CustomerReturn.objects.select_related('order_item__order','order_item__variant__product','location','supplier_item__purchase_order__supplier','supplier_item__product_variant__product')
        if kind=='customer-dispatch':
            qs=qs.filter(disposition='QUARANTINE',dispatched_at__isnull=False,supplier_item__isnull=False)
        r=get_object_or_404(qs,pk=pk); o=r.order_item.order
        fields=[pair('Original sale','မူလဘောင်ချာ',ref('REC',o.pk)),pair('Customer','ဝယ်ယူသူ',o.customer_name or 'Walk-in Customer')]
        if kind=='customer-return':
            fields += [pair('Received by','လက်ခံသူ',r.received_by)]
            if r.location: fields.append(pair('Location','နေရာ',r.location.name))
            return o.pk,document('Customer return','ဝယ်ယူသူ ပြန်အပ်ပြေစာ',ref('CR',r.pk),r.created_at,fields,[section('Returned footwear','ပြန်အပ်ပစ္စည်း',[return_info(r)])],r.notes)
        p=r.supplier_item.purchase_order
        fields += [pair('Purchase order','ဝယ်ယူမှုအော်ဒါ',ref('PO',p.pk)),pair('Supplier','ပစ္စည်းပေးသွင်းသူ',p.supplier.name),pair('Dispatched by','ပြန်ပို့သူ',r.dispatched_by)]
        return o.pk,document('Supplier dispatch','ပေးသွင်းသူထံ ပြန်ပို့ပြေစာ',ref('CR',r.pk),r.dispatched_at,fields,[section('Dispatched footwear','ပြန်ပို့ပစ္စည်း',[return_info(r)])],r.dispatch_notes)
    if kind=='exchange':
        e=get_object_or_404(ProductExchange.objects.select_related('order').prefetch_related('lines__customer_return__order_item__variant__product','lines__location'),pk=pk)
        fields=[pair('Original sale','မူလဘောင်ချာ',ref('REC',e.order_id)),pair('Customer','ဝယ်ယူသူ',e.order.customer_name or 'Walk-in Customer'),pair('Completed by','လဲလှယ်ပေးသူ',e.completed_by)]
        lines=list(e.lines.all())
        returned=[dict(return_info(l.customer_return),unit_price=str(l.original_unit_price),reference=ref('CR',l.customer_return_id)) for l in lines]
        replacements=[dict(name=l.replacement_name,sku=l.replacement_sku,quantity=l.quantity,unit_price=str(l.replacement_unit_price),location=l.location.name) for l in lines]
        amounts=[dict(en='Return value',my='ပြန်အပ်ပစ္စည်းတန်ဖိုး',value=str(e.returned_value)),dict(en='Replacement value',my='လဲပေးပစ္စည်းတန်ဖိုး',value=str(e.replacement_value)),dict(en='Additional payment received',my='ထပ်မံလက်ခံငွေ',value=str(e.additional_paid))]
        if e.debt_reduction or e.refund_amount:
            amounts.extend([dict(en='Debt reduction',my='ပေးရန်ကျန်ငွေ လျှော့ချမှု',value=str(e.debt_reduction)),dict(en='Refund paid',my='ပြန်အမ်းငွေ',value=str(e.refund_amount))])
        doc=document('Product exchange','ပစ္စည်းလဲလှယ်ပြေစာ',ref('EXC',e.pk),e.created_at,fields,[section('Returned footwear','ပြန်အပ်ပစ္စည်း',returned),section('Replacement footwear','လဲလှယ်ပေးသည့်ပစ္စည်း',replacements)],e.notes,amounts)
        if e.refund_amount:
            fields.append(pair('Refund method','ပြန်အမ်းငွေနည်းလမ်း', {'CASH':'ငွေသား / Cash','BANK':'ဘဏ် / Bank','KPAY':'KPay','AYA_PAY':'AYA Pay'}.get(e.refund_method,e.refund_method)))
        doc['payment_method']=e.payment_method if e.additional_paid else ''
        return e.order_id,doc
    if kind=='warehouse-dispatch':
        d=get_object_or_404(SupplierReturnDispatch.objects.filter(return_request__status='RETURNED').select_related('return_request__purchase_order__supplier','return_request__purchase_order_item__product_variant__product','stock__location','processed_by'),return_request_id=pk)
        r=d.return_request;p=r.purchase_order
        fields=[pair('Purchase order','ဝယ်ယူမှုအော်ဒါ',ref('PO',p.pk)),pair('Dispatch reference','ပြန်ပို့အမှတ်',ref('WH',d.pk)),pair('Supplier','ပစ္စည်းပေးသွင်းသူ',p.supplier.name),pair('Location','နေရာ',d.stock.location.name),pair('Dispatched by','ပြန်ပို့သူ',d.processed_by)]
        return None,document('Supplier dispatch','ပေးသွင်းသူထံ ပြန်ပို့ပြေစာ',ref('SR',r.pk),d.processed_at,fields,[section('Dispatched footwear','ပြန်ပို့ပစ္စည်း',[item(r.purchase_order_item.product_variant,d.quantity,reason=r.reason)])],d.notes)
    if kind=='supplier-receipt':
        r=get_object_or_404(SupplierReplacementReceipt.objects.select_related('warehouse_dispatch__return_request__purchase_order__supplier','customer_return__supplier_item__purchase_order__supplier','customer_return__order_item','variant__product','location'),pk=pk)
        if r.warehouse_dispatch_id:
            p=r.warehouse_dispatch.return_request.purchase_order; source=ref('WH',r.warehouse_dispatch_id); order_id=None
        elif r.customer_return_id and r.customer_return.supplier_item_id:
            p=r.customer_return.supplier_item.purchase_order; source=ref('CR',r.customer_return_id);order_id=r.customer_return.order_item.order_id
        else: raise ValidationError('Replacement receipt has no valid dispatch source.')
        fields=[pair('Purchase order','ဝယ်ယူမှုအော်ဒါ',ref('PO',p.pk)),pair('Dispatch reference','ပြန်ပို့အမှတ်',source),pair('Supplier','ပစ္စည်းပေးသွင်းသူ',p.supplier.name),pair('Receive location','လက်ခံနေရာ',r.location.name),pair('Received by','လက်ခံသူ',r.received_by)]
        return order_id,document('Supplier replacement receipt','ပေးသွင်းသူ လဲပေးပစ္စည်း လက်ခံပြေစာ',ref('SRR',r.pk),r.received_at,fields,[section('Received footwear','လက်ခံရရှိပစ္စည်း',[item(r.variant,r.quantity)])],r.notes)
    raise ValidationError('Unsupported voucher type.')

class VoucherRequest(serializers.Serializer):
    request_id=serializers.UUIDField()
    language=serializers.ChoiceField(choices=['en','my'],default='my')

class QueueVoucher(APIView):
    permission_classes=[IsAuthenticated]
    def post(self,request,kind,record_id):
        tenant_only()
        if not (request.user.is_active and (request.user.is_superuser or getattr(request.user,'role',None)=='ADMIN')):
            raise PermissionDenied('Business administrator required.')
        if kind not in KINDS: raise ValidationError('Unsupported voucher type.')
        s=VoucherRequest(data=request.data);s.is_valid(raise_exception=True);d=s.validated_data
        identity={'voucher_kind':kind,'record_id':record_id,'language':d['language']}
        def existing(job):
            if job.document_kind!='VOUCHER_V1' or any(job.payload.get(k)!=v for k,v in identity.items()):
                raise ValidationError('Print request reference already used with different details.')
            return Response(job_status(job))
        try:
            with transaction.atomic():
                prior=ReceiptPrintJob.objects.filter(request_id=d['request_id']).first()
                if prior: return existing(prior)
                order_id,doc=build_snapshot(kind,record_id)
                printer=ReceiptPrinter.objects.filter(name='default',enabled=True).first()
                if not printer: return Response({'detail':'No print agent configured for this shop.'},status=503)
                job,created=ReceiptPrintJob.objects.get_or_create(request_id=d['request_id'],defaults=dict(order_id=order_id,printer=printer,document_kind='VOUCHER_V1',payload={**doc,**identity,'document_kind':'VOUCHER_V1'}))
                return Response(job_status(job),status=201) if created else existing(job)
        except IntegrityError:
            raise ValidationError('Conflicting print request; retry with the same reference.')


def build_snapshot(kind, pk):
    from customers.branding import current_branding
    order_id, doc = _build_snapshot_without_branding(kind, pk)
    return order_id, {**doc, "business": current_branding()}
