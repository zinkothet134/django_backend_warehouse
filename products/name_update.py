"""Admin-only, tenant-scoped and audited bulk renaming of existing products."""
import hashlib
import json
from pathlib import PurePath

from django.db import connection, transaction, IntegrityError, OperationalError
from django.db.models import Q, OuterRef, Subquery
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.response import Response

from inventory.bulk_files import FileProblem, safe_text
from sales.models import OrderItem
from .bulk_product_files import key
from .bulk_product_import import lock_catalog
from .models import Product, ProductVariant, ProductNameUpdateBatch as Batch
from .name_update_files import MAX_FILE, MAX_ROWS, build_template, parse
from .price_export import PriceExportPermission


class Conflict(APIException):
    status_code = 409
    default_detail = 'Catalog has changed. Download a new template and review again.'


def invalid(message):
    raise ValidationError({'detail': str(message)})


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def fingerprint(rows):
    return hashlib.sha256(canonical(rows).encode('utf-8')).hexdigest()


def product_state(p):
    return {
        'product_id': p.pk, 'product_code': f'P-{p.pk}', 'current_name': p.name,
        'brand_id': p.brand_id, 'category_id': p.category_id,
        'brand': p.brand.name if p.brand_id else '',
        'category': p.category.name if p.category_id else '',
    }


def verify_token(state):
    # The same P-code and name can exist in two shops. Bind every row to the
    # authenticated tenant and original product state; never trust a file ID alone.
    tenant = connection.tenant
    identity = [connection.schema_name, str(tenant.pk), state]
    return salted_hmac('chue.product-name-update.v1', canonical(identity),
                       algorithm='sha256').hexdigest()


def products():
    return Product.objects.filter(is_active=True).select_related('brand', 'category')


def filter_products(search):
    qs = products()
    if search:
        q = Q(name__icontains=search) | Q(brand__name__icontains=search) | Q(category__name__icontains=search)
        if search.upper().startswith('P-') and search[2:].isascii() and search[2:].isdigit() and len(search) <= 20:
            n = int(search[2:])
            if 0 < n <= 9223372036854775807:
                q |= Q(pk=n)
        qs = qs.filter(q)
    return qs.order_by('pk')


def check_targets(changes):
    """Do not create a new duplicate in a brand/category, including archives.
    Evaluate final names together so an intentional swap can be approved.
    Existing unrelated duplicate names do not block a rename.
    """
    targets, by_id = {}, {r['product_id']: r for r in changes}
    for r in changes:
        scope = (r['brand_id'], r['category_id'], key(r['new_name']))
        if scope in targets:
            raise FileProblem(f"Product {r['product_code']}: duplicate new name in this brand/category.")
        targets[scope] = r['product_id']
    for pid, bid, cid, name in Product.objects.values_list('pk', 'brand_id', 'category_id', 'name').iterator(chunk_size=500):
        final_name = by_id[pid]['new_name'] if pid in by_id else name
        scope = (bid, cid, key(final_name))
        if scope in targets and targets[scope] != pid:
            raise FileProblem(f"New name conflicts with existing product P-{pid} (including archived products).")


def verify_rows(sources):
    found = {p.pk: product_state(p) for p in products().filter(pk__in=[r['product_id'] for r in sources])}
    changes = []
    for row in sources:
        state = found.get(row['product_id'])
        if state is None:
            raise FileProblem(f"Row {row['row_number']}: product missing or archived. Download a fresh template.")
        if not constant_time_compare(row['verification'], verify_token(state)):
            raise FileProblem(f"Row {row['row_number']}: template is stale or belongs to another business. Download a fresh template.")
        for field in ('product_code', 'current_name', 'brand', 'category'):
            if row[field] not in (state[field], safe_text(state[field])):
                raise FileProblem(f"Row {row['row_number']}: only the new_name column may be edited.")
        if row['new_name'] and row['new_name'] != state['current_name']:
            changes.append({**state, 'new_name': row['new_name']})
    if not changes:
        raise FileProblem('No new product names were entered.')
    check_targets(changes)
    return sorted(changes, key=lambda r: r['product_id'])


def batch_data(b, detail=False):
    data = {
        'id': str(b.pk), 'status': b.status, 'source_name': b.source_name,
        'source_row_count': b.source_row_count, 'changed_count': len(b.rows),
        'submitted_by': b.submitted_by, 'submitted_at': b.submitted_at,
        'resolved_by': b.resolved_by, 'resolved_at': b.resolved_at,
        'review_version': b.review_version,
    }
    if detail:
        data['rows'] = b.rows
    return data


def private(response):
    response['Cache-Control'] = 'private, no-store, max-age=0'
    return response


def actor(request):
    return str(request.user.get_username())[:255]


@api_view(['GET'])
@permission_classes([PriceExportPermission])
def template(request):
    kind = request.query_params.get('kind', 'xlsx')
    if kind not in ('xlsx', 'csv'):
        invalid('Choose Excel or CSV.')
    search = request.query_params.get('search', '').strip()
    if len(search) > 100:
        invalid('Search must be at most 100 characters.')
    rows = []
    for p in filter_products(search)[:MAX_ROWS + 1]:
        state = product_state(p)
        rows.append({**state, 'new_name': '', 'verification': verify_token(state)})
    if not rows:
        invalid('No active products match the export.')
    try:
        body = build_template(rows, kind)
    except FileProblem as exc:
        invalid(exc)
    content_type = ('text/csv; charset=utf-8' if kind == 'csv' else
                    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response = HttpResponse(body, content_type=content_type)
    response['Content-Disposition'] = f'attachment; filename="chue-product-name-update.{kind}"'
    return private(response)


@api_view(['GET', 'POST'])
@permission_classes([PriceExportPermission])
def batches(request):
    if request.method == 'GET':
        return private(Response([batch_data(b) for b in Batch.objects.all()[:50]]))
    upload = request.FILES.get('file')
    if not upload or upload.size > MAX_FILE:
        invalid('Choose an Excel or CSV file up to 8 MB.')
    try:
        source = parse(upload.read(MAX_FILE + 1), upload.name)
        rows = verify_rows(source)
    except FileProblem as exc:
        invalid(exc)
    # Preview creates only an audit record, not product or inventory updates.
    b = Batch.objects.create(rows=rows, source_row_count=len(source), review_version=fingerprint(rows),
                             source_name=PurePath(upload.name).name[:255], submitted_by=actor(request),
                             submitted_by_id=str(request.user.pk))
    return private(Response(batch_data(b, True), status=201))


@api_view(['GET'])
@permission_classes([PriceExportPermission])
def detail(request, batch_id):
    return private(Response(batch_data(get_object_or_404(Batch, pk=batch_id), True)))


def resolve_batch(b, request, status):
    b.status = status
    b.resolved_by = actor(request)
    b.resolved_by_id = str(request.user.pk)
    b.resolved_at = timezone.now()
    b.save(update_fields=['status', 'resolved_by', 'resolved_by_id', 'resolved_at'])


@api_view(['POST'])
@permission_classes([PriceExportPermission])
def approve(request, batch_id):
    if not isinstance(request.data, dict) or request.data.get('confirmed') is not True:
        invalid('Explicit admin confirmation is required.')
    try:
        with transaction.atomic():
            b = get_object_or_404(Batch.objects.select_for_update(), pk=batch_id)
            if request.data.get('review_version') != b.review_version:
                raise Conflict('Review version changed. Open the batch again.')
            if b.status == Batch.Status.APPLIED:
                return private(Response(batch_data(b, True)))  # Idempotent retry.
            if b.status != Batch.Status.REVIEW:
                raise Conflict('This batch is no longer awaiting approval.')
            if not b.rows or fingerprint(b.rows) != b.review_version:
                raise Conflict('The saved review is invalid. Upload again.')
            # Same lock as bulk creation. Serialize catalog mutations and recheck
            # all old names and duplicate targets before writing a single change.
            lock_catalog()
            ids = [r['product_id'] for r in b.rows]
            found = {p.pk: p for p in products().filter(pk__in=ids)}
            for row in b.rows:
                p = found.get(row['product_id'])
                if p is None or product_state(p) != {k: v for k, v in row.items() if k != 'new_name'}:
                    raise Conflict('A reviewed product changed. Cancel this batch and download a fresh template.')
            try:
                check_targets(b.rows)
            except FileProblem as exc:
                raise Conflict(str(exc)) from None

            # Migration freezes existing sale descriptions. Guard older/legacy
            # null snapshots too, before any name is changed. No order quantities,
            # prices, totals, payment records or stock IDs are touched.
            names = ProductVariant.objects.filter(pk=OuterRef('variant_id')).values('product__name')[:1]
            OrderItem.objects.filter(variant__product_id__in=ids,
                                     product_name_at_sale__isnull=True).update(product_name_at_sale=Subquery(names))

            timestamp = timezone.now()
            for row in b.rows:
                p = found[row['product_id']]
                p.name = row['new_name']
                p.updated_at = timestamp
            Product.objects.bulk_update(list(found.values()), ['name', 'updated_at'], batch_size=200)
            resolve_batch(b, request, Batch.Status.APPLIED)
            return private(Response(batch_data(b, True)))
    except (IntegrityError, OperationalError):
        raise Conflict('Catalog is busy or changed. Reopen this batch before trying again.') from None


@api_view(['POST'])
@permission_classes([PriceExportPermission])
@transaction.atomic
def cancel(request, batch_id):
    if not isinstance(request.data, dict) or request.data.get('confirmed') is not True:
        invalid('Explicit confirmation is required.')
    b = get_object_or_404(Batch.objects.select_for_update(), pk=batch_id)
    if b.status == Batch.Status.CANCELLED:
        return private(Response(batch_data(b, True)))
    if b.status != Batch.Status.REVIEW:
        raise Conflict('Only pending name updates can be cancelled.')
    resolve_batch(b, request, Batch.Status.CANCELLED)
    return private(Response(batch_data(b, True)))
