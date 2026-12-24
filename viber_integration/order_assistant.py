"""Phase 2 Lite: tenant-scoped matching, quote and owner-scoped saved cart."""
from decimal import Decimal
from django.db import transaction
from django.db.models import Q, Max, Sum, Prefetch, Value, IntegerField
from django.db.models.functions import Coalesce
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError
from django.shortcuts import get_object_or_404
from accounts.permissions import IsSalesStaff
from products.models import ProductVariant, AttributeValue
from products.pagination import ProductPagination
from sales.models import CartDraft
from sales.order_actions import DraftInput, snapshot, draft_record, staff
from .views import BusinessTenant
from .catalog import product_code
from .order_parser import MAX_MESSAGE, MAX_PAIRS, parse_message
from .assistant_quote import make_quote

LIMIT = 60


def active_variants():
    return ProductVariant.objects.filter(is_active=True,product__is_active=True)


def rows_for(qs, limit=None):
    stock_filter = Q(stock_levels__location__is_active=True)
    qs = qs.select_related('product').prefetch_related(Prefetch('attribute_values',queryset=AttributeValue.objects.select_related('attribute').order_by('attribute_id','id'))).annotate(
        total_available=Coalesce(Sum('stock_levels__quantity_on_hand',filter=stock_filter),Value(0),output_field=IntegerField()),
        checkout_available=Coalesce(Max('stock_levels__quantity_on_hand',filter=stock_filter),Value(0),output_field=IntegerField()),
    ).order_by('product_id','id')
    if limit is not None: qs = qs[:limit]
    return [{'id':v.pk,'product_id':v.product_id,'product_code':product_code(v.product_id),
             'product_name':v.product.name,'sku':v.sku,'attributes':[{'name':a.attribute.name,'value':a.value} for a in v.attribute_values.all()],
             'wholesale_price':str(v.wholesale_price),'total_available':v.total_available,'checkout_available':v.checkout_available} for v in qs]


def criteria_for(hint):
    # Resolve explicit product code / SKU only. No fuzzy auto-assignment.
    query = Q(pk__in=[])
    for code in hint['codes']:
        value = int(code[2:])
        if 0 < value <= 9223372036854775807: query |= Q(product_id=value)
    for sku in hint['skus']:
        if len(sku)<=50: query |= Q(sku__iexact=sku)
    if not hint['codes'] and not hint['skus'] and hint['search_hint']:
        query |= Q(product__name__iexact=hint['search_hint']) | Q(sku__iexact=hint['search_hint'])
    return query


class AssistantView(APIView):
    permission_classes = [IsAuthenticated, IsSalesStaff, BusinessTenant]

    def initial(self, request, *args, **kwargs):
        super().initial(request,*args,**kwargs)
        staff(request)


class MatchInput(serializers.Serializer):
    message = serializers.CharField(max_length=MAX_MESSAGE,trim_whitespace=True)


class AnalyzeMessage(AssistantView):
    def post(self, request):
        data = MatchInput(data=request.data); data.is_valid(raise_exception=True)
        try: hints = parse_message(data.validated_data['message'])
        except ValueError as exc: raise ValidationError({'detail':str(exc)}) from None
        result, unmatched = [], 0
        for hint in hints:
            candidates = rows_for(active_variants().filter(criteria_for(hint)), LIMIT+1)
            if not candidates and not hint['codes'] and not hint['skus'] and hint['quantity'] is None and 'multiple_quantities' not in hint['warnings']:
                unmatched += 1; continue
            if len(candidates)>LIMIT: hint['warnings'].append('too_many_matches')
            candidates = candidates[:LIMIT]
            if not candidates: hint['warnings'].append('no_match')
            result.append({**hint,'candidates':candidates})
        return Response({'suggestions':result,'unmatched_lines':unmatched})


class AssistantCatalog(AssistantView):
    def get(self, request):
        search = request.query_params.get('search','').strip()[:150]
        if search:
            condition = Q(sku__icontains=search)|Q(product__name__icontains=search)|Q(product__brand__name__icontains=search)
            code = search[2:] if search.upper().startswith('P-') else ''
            if code.isascii() and code.isdigit() and len(code)<=18: condition |= Q(product_id=int(code))
            qs = active_variants().filter(condition)
        else:
            qs = active_variants().none()
        if 'page' in request.query_params:
            paginator = ProductPagination()
            ids = qs.order_by('product_id', 'id').values_list('pk', flat=True)
            page = paginator.paginate_queryset(ids, request, view=self)
            return paginator.get_paginated_response(rows_for(active_variants().filter(pk__in=list(page))))
        return Response(rows_for(qs, LIMIT))


class QuoteLine(serializers.Serializer):
    variant = serializers.IntegerField(min_value=1,max_value=9223372036854775807)
    quantity = serializers.IntegerField(min_value=1,max_value=MAX_PAIRS)


class QuoteInput(serializers.Serializer):
    items = QuoteLine(many=True,allow_empty=False,max_length=30)
    def validate_items(self, items):
        if len({x['variant'] for x in items}) != len(items):
            raise ValidationError('Combine quantities for duplicate SKUs before quoting.')
        return sorted(items,key=lambda x:x['variant'])


def calculate(items):
    mapping = {x['variant']:x['quantity'] for x in items}
    rows = rows_for(active_variants().filter(pk__in=mapping))
    if len(rows)!=len(mapping):
        raise ValidationError({'detail':'One or more selected products are unavailable. Search again.'})
    return make_quote([{**row,'quantity':mapping[row['id']]} for row in rows])


class AssistantQuote(AssistantView):
    def post(self, request):
        data = QuoteInput(data=request.data); data.is_valid(raise_exception=True)
        return Response(calculate(data.validated_data['items']))


class SaveInput(QuoteInput):
    quote_version = serializers.RegexField(r'^[0-9a-f]{64}$')
    draft_id = serializers.UUIDField()
    confirmed = serializers.BooleanField()
    customer_name = serializers.CharField(max_length=255,allow_blank=True,default='')
    customer_phone = serializers.CharField(max_length=20,allow_blank=True,default='')
    customer_address = serializers.CharField(max_length=2000,allow_blank=True,default='')


class AssistantDraft(AssistantView):
    @transaction.atomic
    def post(self, request):
        serializer = SaveInput(data=request.data); serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        if not d['confirmed']: raise ValidationError({'detail':'Review and confirm the order before saving.'})
        # Never overwrite a saved cart, even if a client retries after a network error.
        owner = str(request.user.pk)
        existing = CartDraft.objects.select_for_update().filter(pk=d['draft_id'],owner_id=owner).first()
        if existing:
            return Response({'detail':'Draft already exists. Check the saved draft before retrying.'},status=409)
        # Keep current price stable during the draft write. No stock is reserved or changed.
        list(ProductVariant.objects.select_for_update().filter(pk__in=[i['variant'] for i in d['items']]).order_by('pk').values_list('pk',flat=True))
        quote = calculate(d['items'])
        if not quote['ready'] or quote['quote_version']!=d['quote_version']:
            return Response({'detail':'Price or stock changed. Refresh the quote before saving.'},status=409)
        data = {'items':[{'variant':r['id'],'quantity':r['quantity'],'price_at_sale':r['wholesale_price'],'price_overridden':False} for r in quote['lines']],
                'customer_name':d['customer_name'],'customer_phone':d['customer_phone'],'customer_address':d['customer_address'],
                'order_type':'WHOLESALE','payment_method':'CASH','payment_mode':'FULL','amount_paid_input':'0'}
        draft_input = DraftInput(data=data); draft_input.is_valid(raise_exception=True)
        saved_snapshot = snapshot(draft_input.validated_data,request)
        if any(Decimal(i['price_at_sale'])!=Decimal(next(r['wholesale_price'] for r in quote['lines'] if r['id']==i['variant'])) for i in saved_snapshot['items']):
            return Response({'detail':'Price changed. Refresh the quote before saving.'},status=409)
        draft,created = CartDraft.objects.get_or_create(pk=d['draft_id'],defaults={'owner_id':owner,'snapshot':saved_snapshot})
        if not created:
            return Response({'detail':'Draft ID already used. Check saved carts.'},status=409)
        return Response(draft_record(draft,request),status=201)


class AssistantDraftStatus(AssistantView):
    def get(self, request, draft_id):
        obj = get_object_or_404(CartDraft,pk=draft_id,owner_id=str(request.user.pk))
        return Response(draft_record(obj,request))
