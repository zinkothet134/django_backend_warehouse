from decimal import Decimal
import hashlib
import hmac
import json
import os
from urllib.parse import urlsplit

from django.db import connection, transaction
from django.db.models import Q, Sum, Value, IntegerField, Prefetch
from django.db.models.functions import Coalesce
from django.http import HttpResponse, Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_safe
from rest_framework import serializers
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.exceptions import ValidationError

from accounts.permissions import IsAdminUser
from customers.models import Domain
from products.models import Product, ProductVariant, AttributeValue
from products.pagination import ProductPagination
from .catalog import code_line, make_preview, product_code
from .client import ConfigurationError, ViberError, parse_config, account_info, call_viber
from .models import ViberConnection, ViberPost
from .photos import PhotoError, prepare_photo


class BusinessTenant(BasePermission):
    def has_permission(self, request, view):
        schema = getattr(connection, 'schema_name', None)
        tenant = getattr(connection, 'tenant', None)
        return bool(schema and schema != 'public' and getattr(tenant, 'schema_name', None) == schema)


class AdminView(APIView):
    permission_classes = [IsAuthenticated, IsAdminUser, BusinessTenant]


def current_config():
    config = parse_config(os.environ.get('VIBER_CHANNELS_JSON'), getattr(connection, 'schema_name', None))
    tenant = getattr(connection, 'tenant', None)
    if not tenant or getattr(tenant, 'schema_name', None) != config.schema:
        raise ConfigurationError('No valid tenant context.')
    host = urlsplit(config.origin).hostname
    if not Domain.objects.filter(tenant_id=tenant.pk, domain__iexact=host).exists():
        raise ConfigurationError('The configured HTTPS host is not assigned to this business.')
    return config


def connected(config):
    obj = ViberConnection.objects.filter(pk=1, fingerprint=config.fingerprint).first()
    if not obj:
        raise ConfigurationError('Test the channel and register its webhook first.')
    return obj


def config_error(exc):
    return Response({'detail':str(exc)}, status=409)


def provider_error(exc):
    return Response({'detail':str(exc)}, status=502)


class ChannelStatus(AdminView):
    def get(self, request):
        try:
            config = current_config()
        except ConfigurationError as exc:
            return Response({'configured':False,'connected':False,'detail':str(exc)})
        obj = ViberConnection.objects.filter(pk=1, fingerprint=config.fingerprint).first()
        return Response({'configured':True,'connected':bool(obj), 'channel_name':obj.channel_name if obj else '', 'channel_id':obj.channel_id if obj else '', 'connected_at':obj.connected_at if obj else None})


class ChannelTest(AdminView):
    def post(self, request):
        try:
            config=current_config()
            info=account_info(config)
        except ConfigurationError as exc:
            return config_error(exc)
        except ViberError as exc:
            return provider_error(exc)
        return Response({'channel_id':info['channel_id'],'channel_name':info['channel_name']})


class SetupInput(serializers.Serializer):
    channel_id=serializers.CharField(max_length=255)
    confirmed=serializers.BooleanField()


class ChannelSetup(AdminView):
    def post(self, request):
        data=SetupInput(data=request.data);data.is_valid(raise_exception=True)
        if not data.validated_data['confirmed']:
            raise ValidationError('Confirm the selected channel before registering its webhook.')
        try:
            config=current_config()
            info=account_info(config)
            if info['channel_id'] != data.validated_data['channel_id']:
                return Response({'detail':'Channel changed. Test the connection again.'},status=409)
            webhook=config.origin + reverse('viber-webhook',args=[config.webhook_key])
            call_viber(config,'set_webhook',{'url':webhook})
            ViberConnection.objects.update_or_create(pk=1,defaults={**info,'fingerprint':config.fingerprint})
        except ConfigurationError as exc:
            return config_error(exc)
        except ViberError as exc:
            return provider_error(exc)
        return Response({'connected':True,'channel_name':info['channel_name'],'channel_id':info['channel_id']})


@csrf_exempt
@require_POST
def channel_webhook(request, key):
    # Only an initial webhook availability probe is supported. No data changes.
    try:
        config=current_config()
    except ConfigurationError:
        raise Http404
    if not hmac.compare_digest(config.webhook_key,key):
        raise Http404
    try:
        if len(request.body)>4096:
            return HttpResponse(status=413)
        body=json.loads(request.body)
        if not isinstance(body,dict) or body.get('event')!='webhook':
            return HttpResponse(status=400)
    except (ValueError, UnicodeError):
        return HttpResponse(status=400)
    return HttpResponse(status=200)


def variant_rows(product, variant_ids=None):
    qs=ProductVariant.objects.filter(product=product, is_active=True).prefetch_related(Prefetch('attribute_values', queryset=AttributeValue.objects.select_related('attribute').order_by('attribute_id','id'))).annotate(
        available=Coalesce(Sum('stock_levels__quantity_on_hand',filter=Q(stock_levels__location__is_active=True)),Value(0),output_field=IntegerField())
    ).order_by('id')
    if variant_ids is not None:
        qs=qs.filter(pk__in=variant_ids)
    return [{'id':v.pk,'sku':v.sku,'attributes':[{'name':a.attribute.name,'value':a.value} for a in v.attribute_values.all()], 'wholesale_price':str(v.wholesale_price),'available':v.available} for v in qs]


class CatalogSearch(AdminView):
    def get(self, request):
        term=request.query_params.get('search','').strip()[:100]
        qs=Product.objects.filter(is_active=True)
        if term:
            code_id=term[2:] if term.upper().startswith('P-') else ''
            condition=Q(name__icontains=term)|Q(variants__sku__icontains=term)|Q(brand__name__icontains=term)
            if code_id.isascii() and code_id.isdigit() and len(code_id)<=18:
                condition|=Q(pk=int(code_id))
            qs=qs.filter(condition).distinct()
        qs = qs.order_by('name', 'id')
        def records(products):
            return [{'id':p.pk,'name':p.name,'code':product_code(p.pk)} for p in products]
        if 'page' in request.query_params:
            paginator = ProductPagination()
            page = paginator.paginate_queryset(qs, request, view=self)
            return paginator.get_paginated_response(records(page))
        return Response(records(qs[:50]))


class CatalogProduct(AdminView):
    def get(self, request, product_id):
        product=get_object_or_404(Product,pk=product_id,is_active=True)
        return Response({'id':product.pk,'name':product.name,'code':product_code(product.pk),'variants':variant_rows(product)})


class PreviewInput(serializers.Serializer):
    product_id=serializers.IntegerField(min_value=1)
    variant_ids=serializers.ListField(child=serializers.IntegerField(min_value=1),min_length=1,max_length=30)
    bundle_size=serializers.IntegerField(min_value=1,max_value=100,default=1)
    def validate_variant_ids(self, value):
        if len(set(value))!=len(value):
            raise serializers.ValidationError('Do not select duplicate variants.')
        return sorted(value)


def prepare_preview(data):
    product=get_object_or_404(Product,pk=data['product_id'],is_active=True)
    rows=variant_rows(product,data['variant_ids'])
    if len(rows)!=len(data['variant_ids']):
        raise ValidationError('Select active variants of this product only.')
    if any(row['available']<=0 or Decimal(row['wholesale_price'])<=0 for row in rows):
        raise ValidationError('Select only variants with positive wholesale price and available stock.')
    if sum(row['available'] for row in rows)<data['bundle_size']:
        raise ValidationError('The selected stock cannot make one bundle.')
    result=make_preview(product.pk,product.name,rows,data['bundle_size'])
    if len(result['caption'])>768:
        raise ValidationError('Caption is too long for Viber. Select fewer sizes or colors.')
    return result


class PostPreview(AdminView):
    def post(self, request):
        serializer=PreviewInput(data=request.data);serializer.is_valid(raise_exception=True)
        return Response(prepare_preview(serializer.validated_data))


class PublishInput(PreviewInput):
    request_id=serializers.UUIDField()
    preview_version=serializers.RegexField(r'^[0-9a-f]{64}$')
    caption=serializers.CharField(max_length=768,trim_whitespace=True)
    channel_id=serializers.CharField(max_length=255)
    confirmed=serializers.BooleanField()
    image=serializers.FileField()

    def validate(self,data):
        if not data['confirmed']:
            raise serializers.ValidationError('Confirm publishing to the channel.')
        if data['caption'].splitlines()[0].strip()!=code_line(product_code(data['product_id'])):
            raise serializers.ValidationError('Keep the product code on the first line of the caption.')
        return data


def post_record(post):
    return {'id':str(post.pk),'product_name':post.product_name,'product_code':post.product_code,'variants':post.variants,'bundle_size':post.bundle_size,'caption':post.caption,'channel_name':post.channel_name,'state':post.state,'detail':post.detail,'created_by':post.created_by,'created_at':post.created_at,'updated_at':post.updated_at}


class PostHistory(AdminView):
    def get(self,request):
        return Response([post_record(p) for p in ViberPost.objects.defer('image_jpeg').all()[:50]])


class PostDetail(AdminView):
    def get(self,request,post_id):
        return Response(post_record(get_object_or_404(ViberPost.objects.defer('image_jpeg'),pk=post_id)))


class PublishPost(AdminView):
    def post(self, request):
        # Multipart form data is used for the uploaded product picture.
        fields={key:request.data.get(key) for key in ('product_id','variant_ids','bundle_size','request_id','preview_version','caption','channel_id','confirmed','image')}
        if isinstance(fields['variant_ids'],str):
            try:
                fields['variant_ids']=json.loads(fields['variant_ids'])
            except ValueError:
                raise ValidationError('Invalid selected variants.')
        serializer=PublishInput(data=fields);serializer.is_valid(raise_exception=True)
        d=serializer.validated_data
        try:
            photo=prepare_photo(d['image'])
        except PhotoError as exc:
            raise ValidationError({'image':str(exc)})
        # The same UUID may be checked/retried but is never submitted to Viber twice.
        digest_input={k:d[k] for k in ('product_id','variant_ids','bundle_size','preview_version','caption','channel_id')}
        digest=hashlib.sha256(json.dumps(digest_input,sort_keys=True,ensure_ascii=False).encode()+photo).hexdigest()
        existing=ViberPost.objects.defer('image_jpeg').filter(pk=d['request_id']).first()
        if existing:
            if existing.request_hash != digest:
                return Response({'detail':'Request ID already used for a different post.'},status=409)
            return Response(post_record(existing))
        try:
            config=current_config()
            conn=connected(config)
        except ConfigurationError as exc:
            return config_error(exc)
        if conn.channel_id != d['channel_id']:
            return Response({'detail':'Channel changed. Test the connection again.'},status=409)
        preview=prepare_preview(d)
        if preview['preview_version'] != d['preview_version']:
            return Response({'detail':'Product price, stock or variants changed. Generate a fresh preview.'},status=409)
        # Commit before the remote API call, so the external service can fetch the JPEG.
        # ATOMIC_REQUESTS is not enabled in this project; this endpoint explicitly opts out in urls.py.
        with transaction.atomic():
            post,created=ViberPost.objects.get_or_create(pk=d['request_id'],defaults={
                'product_id':d['product_id'],'product_name':preview['product_name'],'product_code':preview['product_code'],
                'variants':preview['variants'],'bundle_size':d['bundle_size'],'caption':d['caption'],'image_jpeg':photo,
                'request_hash':digest,'channel_id':conn.channel_id,'channel_name':conn.channel_name,'created_by':str(request.user)[:255],
            })
        if not created:
            if post.request_hash != digest:
                return Response({'detail':'Request ID already used for a different post.'},status=409)
            return Response(post_record(post))
        media=config.origin+reverse('viber-post-image',args=[post.media_id])
        try:
            result=call_viber(config,'post',{'from':conn.sender_id,'type':'picture','text':post.caption,'media':media})
            post.state=ViberPost.State.SENT
            token=result.get('message_token')
            post.message_token=str(token)[:100] if isinstance(token,(str,int)) else ''
        except ViberError as exc:
            post.state=ViberPost.State.UNKNOWN if exc.uncertain else ViberPost.State.FAILED
            post.detail=str(exc)[:255]
        post.save(update_fields=['state','detail','message_token','updated_at'])
        return Response(post_record(post),status=201)


@require_safe
def post_image(request, media_id):
    # An unguessable ID is the public access capability for the intended advertising image.
    # django-tenants selects the schema from the host; public/schema mismatches fail closed.
    if not getattr(connection,'schema_name',None) or connection.schema_name=='public' or getattr(getattr(connection,'tenant',None),'schema_name',None)!=connection.schema_name:
        raise Http404
    post=get_object_or_404(ViberPost.objects.only('image_jpeg'),media_id=media_id,state__in=[ViberPost.State.PENDING,ViberPost.State.SENT,ViberPost.State.UNKNOWN])
    response=HttpResponse(bytes(post.image_jpeg),content_type='image/jpeg')
    response['Cache-Control']='no-store'
    response['X-Content-Type-Options']='nosniff'
    return response
