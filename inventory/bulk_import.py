"""Tenant-scoped stock imports. All inventory writes are atomic and explicit."""
import hashlib
import json
import re
from decimal import Decimal
import unicodedata
import uuid
from pathlib import PurePath

from django.db import connection, transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from products.models import Product, ProductVariant
from products.pack_sizes import PACK_SIZES
from .models import Stock, WarehouseLocation, StockImportBatch as Batch, StockImportEvent
from .bulk_files import STOCK_MAX_FILE, MAX_ROWS, FileProblem, build_template, match_rows, read_table, stock_after, PACK_HEADER


class Conflict(APIException):
    status_code = 409
    default_detail = 'The data has changed. Refresh and try again.'


class ImportPermission(BasePermission):
    def has_permission(self, request, view):
        schema = getattr(connection, 'schema_name', None)
        return bool(schema and schema != 'public'
                    and getattr(getattr(connection, 'tenant', None), 'schema_name', None) == schema
                    and request.user.is_authenticated and request.user.is_active
                    and request.user.role in ('ADMIN', 'WAREHOUSE'))


def admin(request):
    if request.user.role != 'ADMIN':
        raise PermissionDenied('Admin approval is required.')


def invalid(message):
    raise ValidationError({'detail': message})


def actor(request):
    return str(request.user.get_username())[:255]


def event(batch, request, action, details=None):
    StockImportEvent.objects.create(batch=batch, action=action, actor=actor(request),
                                    actor_id=str(request.user.pk), details=details or {})


def positive_id(value):
    if isinstance(value, bool) or len(str(value)) > 10 or not str(value).isascii() or not str(value).isdigit():
        invalid('Invalid ID.')
    n = int(value)
    if not 0 < n <= 2147483647:
        invalid('Invalid ID.')
    return n


def snapshot(v):
    attrs = sorted(f'{a.attribute.name}: {a.value}' for a in v.attribute_values.all())
    return {'id': v.pk, 'sku': v.sku, 'product_id': v.product_id,
            'product': v.product.name, 'variant': ', '.join(attrs) or 'Standard',
            'cost_price': str(v.cost_price), 'retail_price': str(v.retail_price),
            'wholesale_price': str(v.wholesale_price), PACK_HEADER: v.online_wholesale_pack_size}


def catalog_qs():
    return ProductVariant.objects.filter(is_active=True, product__is_active=True)


def state(location_id, ids, lock=False, legacy=False):
    lqs = WarehouseLocation.objects.all()
    if lock:
        lqs = lqs.select_for_update()
    location = lqs.filter(pk=location_id, is_active=True).first()
    if not location:
        raise Conflict('The selected warehouse is no longer active or available.')
    if lock:
        product_ids = ProductVariant.objects.filter(pk__in=ids).values_list('product_id', flat=True)
        list(Product.objects.filter(pk__in=product_ids).order_by('pk').select_for_update())
        list(ProductVariant.objects.filter(pk__in=ids).order_by('pk').select_for_update())
    variants = list(catalog_qs().filter(pk__in=ids).order_by('pk')
                    .select_related('product').prefetch_related('attribute_values__attribute'))
    if len(variants) != len(ids):
        raise Conflict('One or more SKUs are missing or inactive. Review the catalog again.')
    rows = [snapshot(v) for v in variants]
    if legacy:
        for row in rows:
            row.pop(PACK_HEADER)
    if any(v.cost_price < 0 or v.retail_price < 0 or v.wholesale_price < 0 for v in variants):
        invalid('Negative prices are not allowed.')
    if any(len(str(x[k])) > 500 for x in rows for k in ('product', 'variant')):
        invalid('An approved product description is too long for the spreadsheet.')
    loc = {'id': location.pk, 'name': str(location)}
    version = hashlib.sha256(json.dumps([loc, rows], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return loc, rows, version


def selected_ids(data):
    raw = data.get('variant_ids', [])
    skus = data.get('skus', [])
    if not isinstance(raw, list) or not isinstance(skus, list) or len(raw) + len(skus) > MAX_ROWS:
        invalid(f'Choose 1–{MAX_ROWS} SKUs.')
    ids = set(positive_id(x) for x in raw)
    if any(not isinstance(s, str) or not s.strip() or len(s.strip()) > 50 for s in skus):
        invalid('Enter valid SKU codes.')
    codes = set(s.strip() for s in skus)
    if codes:
        matches = dict(catalog_qs().filter(sku__in=codes).values_list('sku', 'id'))
        missing = codes - matches.keys()
        if missing:
            invalid('Unknown or inactive SKU: ' + ', '.join(sorted(missing)[:10]))
        ids.update(matches.values())
    if not ids or len(ids) > MAX_ROWS:
        invalid(f'Choose 1–{MAX_ROWS} SKUs.')
    return sorted(ids)


def rows_for_user(rows, request):
    return [{k: v for k, v in row.items() if k != 'cost_price' or request.user.role == 'ADMIN'}
            for row in rows]


def can_post(batch, request):
    return batch.status == Batch.Status.STAGED and (
        request.user.role == 'ADMIN' or
        (batch.mode == Batch.Mode.RECEIVE and batch.uploaded_by_id == str(request.user.pk)
         and not any('pack_after' in row for row in batch.preview_rows)))


def serialize(batch, request, detail=False):
    data = {'id': str(batch.pk), 'reference': batch.reference, 'mode': batch.mode, 'status': batch.status,
            'location': batch.location, 'row_count': len(batch.approved_rows),
            'approved_by': batch.approved_by, 'approved_at': batch.approved_at,
            'uploaded_by': batch.uploaded_by, 'uploaded_at': batch.uploaded_at,
            'posted_by': batch.posted_by, 'posted_at': batch.posted_at, 'updated_at': batch.updated_at,
            'can_post': can_post(batch, request),
            'can_upload': batch.status == Batch.Status.APPROVED or (
                batch.status == Batch.Status.STAGED and (request.user.role == 'ADMIN' or
                                                        batch.uploaded_by_id == str(request.user.pk))),
            'can_cancel': request.user.role == 'ADMIN' and batch.status in (Batch.Status.APPROVED, Batch.Status.STAGED)}
    if detail:
        recent_events = list(batch.events.order_by('-id').values('action', 'actor', 'created_at', 'details')[:50])
        for e in recent_events:
            e['details'].pop('rows', None)  # Full historic rows remain in the tenant audit table.
        data.update(approved_rows=rows_for_user(batch.approved_rows, request),
                    preview_rows=batch.preview_rows, preview_version=batch.preview_version,
                    upload_name=batch.upload_name, events=recent_events)
    return data


def assert_catalog(batch):
    legacy = all(PACK_HEADER not in r for r in batch.approved_rows)
    _, _, version = state(batch.location['id'], [r['id'] for r in batch.approved_rows], lock=True, legacy=legacy)
    if version != batch.approval_version:
        raise Conflict('Approved catalog, prices, bundle sizes, or warehouse changed. Admin must cancel this batch and approve a new reference.')


def get_batch(batch_id, lock=False):
    qs = Batch.objects.select_for_update() if lock else Batch.objects.all()
    return get_object_or_404(qs, pk=batch_id)


@api_view(['GET'])
@permission_classes([ImportPermission])
def locations(request):
    admin(request)
    return Response([{'id': x.pk, 'name': str(x)} for x in WarehouseLocation.objects.filter(is_active=True).order_by('name', 'pk')])


@api_view(['GET'])
@permission_classes([ImportPermission])
def catalog(request):
    admin(request)
    q = request.query_params.get('search', '').strip()[:100]
    qs = catalog_qs()
    if q:
        expr = Q(sku__icontains=q) | Q(product__name__icontains=q) | Q(product__brand__name__icontains=q)
        if q.upper().startswith('P-') and q[2:].isdigit() and len(q) < 12:
            expr |= Q(product_id=int(q[2:]))
        qs = qs.filter(expr)
    qs = qs.order_by('sku', 'pk').select_related('product').prefetch_related('attribute_values__attribute')
    if request.query_params.get('all') == '1':
        # Fetch exactly the current matching tenant catalog. Never return a
        # truncated list that could be mistaken for a complete stock template.
        variants = list(qs[:MAX_ROWS + 1])
        if len(variants) > MAX_ROWS:
            invalid(f'More than {MAX_ROWS} SKUs match. Filter by product or brand and create separate approved batches.')
        return Response({'results': [snapshot(v) for v in variants], 'count': len(variants)})
    # Keep the original response for older deployed clients during rollout.
    if 'page' not in request.query_params:
        return Response([snapshot(v) for v in qs[:100]])
    page = positive_id(request.query_params['page'])
    page_size = 100
    total = qs.count()
    start = (page - 1) * page_size
    if page > 1 and start >= total:
        invalid('Catalog page is no longer available. Search again.')
    return Response({'results': [snapshot(v) for v in qs[start:start + page_size]],
                     'count': total, 'page': page, 'page_size': page_size})


PRICE_FIELDS = ('cost_price', 'wholesale_price', 'retail_price')


def price_values(data, *, expected=False):
    # Use exact decimal strings rather than binary floats or silently rounded
    # prices. Zero is supported by the existing catalog (including unset prices).
    if not isinstance(data, dict) or set(data) != set(PRICE_FIELDS):
        invalid('Provide cost, wholesale and retail prices.')
    values = {}
    pattern = r'-?[0-9]{1,8}(?:\.[0-9]{1,2})?' if expected else r'[0-9]{1,8}(?:\.[0-9]{1,2})?'
    for field in PRICE_FIELDS:
        value = data[field]
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            invalid(f'{field}: enter an amount from 0 to 99,999,999.99 with at most two decimal places.')
        values[field] = Decimal(value).quantize(Decimal("0.01"))
    return values


@api_view(['POST'])
@permission_classes([ImportPermission])
@transaction.atomic
def update_catalog_prices(request, variant_id):
    """Save exactly one active catalog SKU's prices, without changing inventory."""
    admin(request)
    data = request.data
    if (not isinstance(data, dict) or
            set(data) != {'expected_sku', 'expected_prices', 'prices', 'confirmed'} or
            data.get('confirmed') is not True or not isinstance(data.get('expected_sku'), str)):
        invalid('Confirm the catalog price change and provide the original SKU and prices.')
    expected = price_values(data['expected_prices'], expected=True)
    prices = price_values(data['prices'])
    # Match the stock approval lock order: product first, then variant. An
    # approval or stock posting cannot race past this price change.
    variant_id = positive_id(variant_id)
    product_id = catalog_qs().filter(pk=variant_id).values_list('product_id', flat=True).first()
    if product_id is None:
        raise Conflict('This SKU is missing or inactive. Refresh the catalog.')
    product = Product.objects.select_for_update().filter(pk=product_id, is_active=True).first()
    if product is None:
        raise Conflict('This product is missing or inactive. Refresh the catalog.')
    variant = ProductVariant.objects.select_for_update().filter(
        pk=variant_id, product_id=product.pk, is_active=True).first()
    if variant is None or variant.sku != data['expected_sku']:
        raise Conflict('This SKU changed. Refresh the catalog before editing.')
    if any(getattr(variant, field) != expected[field] for field in PRICE_FIELDS):
        raise Conflict('Catalog prices changed since you loaded this row. Cancel editing, then search or review again.')
    changed = [field for field in PRICE_FIELDS if getattr(variant, field) != prices[field]]
    for field in changed:
        setattr(variant, field, prices[field])
    if changed:
        variant.save(update_fields=changed)
    # Previously approved snapshots are intentionally untouched. Existing
    # assert_catalog checks require a new approval if their prices changed.
    return Response(snapshot(variant))


@api_view(['POST'])
@permission_classes([ImportPermission])
@transaction.atomic
def update_bundle_sizes(request):
    """Admin-only all-or-nothing edit for selected active SKUs, not inventory."""
    admin(request)
    data = request.data
    if (not isinstance(data, dict) or set(data) != {'confirmed', 'pack_size', 'rows'}
            or data['confirmed'] is not True):
        invalid('Confirm the bundle change and provide the selected SKUs.')
    size = data['pack_size']
    if type(size) is not int or size not in PACK_SIZES:
        invalid('Bundle size must be 0 or a whole number from 3 to 10.')
    rows = data['rows']
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
        invalid(f'Choose 1–{MAX_ROWS} SKUs.')
    expected = {}
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {'id', 'expected_sku', 'expected_pack_size'}
                or not isinstance(row['expected_sku'], str) or not 1 <= len(row['expected_sku']) <= 50
                or type(row['expected_pack_size']) is not int or row['expected_pack_size'] not in PACK_SIZES):
            invalid('Provide the original SKU and bundle size for every selected row.')
        pk = positive_id(row['id'])
        if pk in expected:
            invalid('Duplicate SKU.')
        expected[pk] = row
    product_ids = set(ProductVariant.objects.filter(pk__in=expected).values_list('product_id', flat=True))
    locked_products = list(Product.objects.filter(pk__in=product_ids, is_active=True)
                           .order_by('pk').select_for_update())
    variants = list(ProductVariant.objects.filter(pk__in=expected, is_active=True,
                    product_id__in=[p.pk for p in locked_products]).order_by('pk').select_for_update())
    if len(variants) != len(expected) or any(
        v.sku != expected[v.pk]['expected_sku'] or
        v.online_wholesale_pack_size != expected[v.pk]['expected_pack_size'] for v in variants
    ):
        raise Conflict('One or more selected SKUs or bundle sizes changed. Refresh before editing.')
    changed = [v for v in variants if v.online_wholesale_pack_size != size]
    for v in changed:
        v.online_wholesale_pack_size = size
    if changed:
        ProductVariant.objects.bulk_update(changed, ['online_wholesale_pack_size'], batch_size=250)
    return Response({'rows': [snapshot(v) for v in catalog_qs().filter(pk__in=expected)
                    .order_by('pk').select_related('product').prefetch_related('attribute_values__attribute')],
                     'changed': len(changed)})


@api_view(['POST'])
@permission_classes([ImportPermission])
def review(request):
    admin(request)
    loc, rows, version = state(positive_id(request.data.get('location_id')), selected_ids(request.data))
    return Response({'location': loc, 'rows': rows, 'review_version': version})


@api_view(['GET', 'POST'])
@permission_classes([ImportPermission])
@transaction.atomic
def batches(request):
    if request.method == 'GET':
        # Exact reference filtering keeps older batches discoverable.
        qs = Batch.objects.all()
        q = request.query_params.get('reference', '').strip()[:80]
        if q:
            qs = qs.filter(reference__icontains=q)
        return Response([serialize(b, request) for b in qs[:100]])
    admin(request)
    data = request.data
    if data.get('confirmed') is not True or data.get('mode') not in Batch.Mode.values:
        invalid('Confirm the reviewed product list and select a valid stock mode.')
    ref = data.get('reference')
    if not isinstance(ref, str):
        invalid('Enter a unique reference.')
    ref = unicodedata.normalize('NFKC', ref).strip().upper()
    if not ref or len(ref) > 80 or any(unicodedata.category(c).startswith('C') for c in ref):
        invalid('Enter a valid reference (1–80 characters).')
    loc, rows, version = state(positive_id(data.get('location_id')), selected_ids(data), lock=True)
    if data.get('review_version') != version:
        raise Conflict('The catalog changed after review. Review products and prices again.')
    b, created = Batch.objects.get_or_create(reference=ref, defaults={
        'mode': data['mode'], 'location': loc, 'approved_rows': rows,
        'approval_version': version, 'approved_by': actor(request)})
    if not created:
        raise Conflict('This batch reference already exists. Open it from the import history.')
    event(b, request, 'APPROVED', {'row_count': len(rows)})
    return Response(serialize(b, request, True), status=201)


@api_view(['GET'])
@permission_classes([ImportPermission])
def batch_detail(request, batch_id):
    return Response(serialize(get_batch(batch_id), request, True))


@api_view(['GET'])
@permission_classes([ImportPermission])
def template(request, batch_id):
    b = get_batch(batch_id)
    kind = request.query_params.get('kind', 'xlsx')
    if kind not in ('xlsx', 'csv'):
        invalid('Choose xlsx or csv.')
    body = build_template(b.reference, b.location['name'], b.approved_rows, kind)
    response = HttpResponse(body, content_type=('text/csv; charset=utf-8' if kind == 'csv' else
                            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'))
    response['Content-Disposition'] = f'attachment; filename="stock-import-{b.pk}.{kind}"'
    response['Cache-Control'] = 'private, no-store'
    return response


def stock_snapshot(stock):
    return {'stock_id': stock.pk if stock else None,
            'before': stock.quantity_on_hand if stock else 0,
            'stock_updated_at': stock.last_updated.isoformat() if stock else None}


@api_view(['POST'])
@permission_classes([ImportPermission])
@transaction.atomic
def upload(request, batch_id):
    b = get_batch(batch_id, lock=True)
    if not serialize(b, request)['can_upload']:
        raise Conflict('This batch cannot be uploaded or replaced by your account.')
    file = request.FILES.get('file')
    if not file or file.size > STOCK_MAX_FILE:
        invalid('Choose an Excel or CSV file up to 8 MB.')
    raw = file.read(STOCK_MAX_FILE + 1)
    try:
        selected = match_rows(read_table(raw, file.name), b.approved_rows, b.reference, b.location['name'], b.mode)
    except FileProblem as e:
        invalid(str(e))
    if any('pack_after' in row for row in selected):
        admin(request)
    assert_catalog(b)
    stock = {s.variant_id: s for s in Stock.objects.filter(location_id=b.location['id'],
                                                        variant_id__in=[r['variant_id'] for r in selected])}
    approved = {r['id']: r for r in b.approved_rows}
    preview = []
    try:
        for row in selected:
            pk = row['variant_id']
            old = stock_snapshot(stock.get(pk))
            preview.append({**row, **old, 'sku': approved[pk]['sku'], 'product': approved[pk]['product'],
                            'variant': approved[pk]['variant'],
                            'after': stock_after(old['before'], row['quantity'], b.mode)})
    except FileProblem as e:
        invalid(str(e))
    b.preview_rows = preview
    b.preview_version = uuid.uuid4()
    b.upload_sha256 = hashlib.sha256(raw).hexdigest()
    b.upload_name = PurePath(file.name).name[:255]
    b.uploaded_by = actor(request)
    b.uploaded_by_id = str(request.user.pk)
    b.uploaded_at = timezone.now()
    b.status = Batch.Status.STAGED
    b.save()
    event(b, request, 'UPLOADED', {'row_count': len(preview), 'sha256': b.upload_sha256,
                                   'filename': b.upload_name, 'preview_version': str(b.preview_version),
                                   'rows': preview})
    return Response(serialize(b, request, True))


@api_view(['POST'])
@permission_classes([ImportPermission])
@transaction.atomic
def post_stock(request, batch_id):
    b = get_batch(batch_id, lock=True)
    if request.data.get('confirmed') is not True or not b.preview_version or str(b.preview_version) != request.data.get('preview_version'):
        raise Conflict('Confirm the latest uploaded preview.')
    if b.status == Batch.Status.POSTED:
        return Response(serialize(b, request, True))  # Safe retry, no second inventory write.
    if not can_post(b, request):
        raise PermissionDenied('Only the receipt uploader or admin may post receipts; an admin must approve physical counts and bundle edits.')
    assert_catalog(b)
    rows = sorted(b.preview_rows, key=lambda x: x['variant_id'])
    stock = {s.variant_id: s for s in Stock.objects.select_for_update().filter(
        location_id=b.location['id'], variant_id__in=[r['variant_id'] for r in rows]).order_by('variant_id')}
    changes = []
    for row in rows:
        s = stock.get(row['variant_id'])
        if any(row[k] != v for k, v in stock_snapshot(s).items()):
            raise Conflict('Stock changed after upload. Recheck quantities and upload a new preview.')
        if s is None:
            s, created = Stock.objects.select_for_update().get_or_create(
                location_id=b.location['id'], variant_id=row['variant_id'])
            if not created:
                raise Conflict('Stock changed after upload. Recheck quantities and upload a new preview.')
        changes.append((s, row['after']))
    updated_at = timezone.now()
    for s, after in changes:
        s.quantity_on_hand = after
        s.last_updated = updated_at
    Stock.objects.bulk_update([s for s, _ in changes],
                              ['quantity_on_hand', 'last_updated'], batch_size=250)
    # The catalog rows were locked and revalidated by assert_catalog above.
    # Apply bundle metadata in the same transaction as inventory and audit.
    pack_groups = {}
    for row in rows:
        if 'pack_after' in row:
            pack_groups.setdefault(row['pack_after'], []).append(row['variant_id'])
    for size, variant_ids in pack_groups.items():
        ProductVariant.objects.filter(pk__in=variant_ids).update(online_wholesale_pack_size=size)
    b.status = Batch.Status.POSTED
    b.posted_by = actor(request)
    b.posted_at = timezone.now()
    b.save()
    event(b, request, 'POSTED', {'preview_version': str(b.preview_version),
                                 'row_count': len(rows), 'rows': rows})
    return Response(serialize(b, request, True))


@api_view(['POST'])
@permission_classes([ImportPermission])
@transaction.atomic
def cancel(request, batch_id):
    admin(request)
    b = get_batch(batch_id, lock=True)
    if b.status not in (Batch.Status.APPROVED, Batch.Status.STAGED):
        raise Conflict('Only unposted batches can be cancelled.')
    reason = request.data.get('reason')
    if request.data.get('confirmed') is not True or not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        invalid('Confirm cancellation and provide a reason (1–500 characters).')
    b.status = Batch.Status.CANCELLED
    b.save()
    event(b, request, 'CANCELLED', {'reason': reason.strip()})
    return Response(serialize(b, request, True))
