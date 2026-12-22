"""New catalog creation only; no existing product, stock or financial updates."""
import hashlib
import json
import uuid
from pathlib import PurePath

from django.db import connection, transaction, IntegrityError, OperationalError
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from .models import Brand, Category, Attribute, AttributeValue, Product, ProductVariant, ProductImportBatch as Batch
from .bulk_product_files import (FileProblem, MAX_FILE, parse, template, key, reference,
                                 generated_codes, warnings, text_value, dynamic_columns, MAX_DYNAMIC_ATTRIBUTES)

SIZE_NAMES = {'size', 'ဆိုဒ်', 'ဆိုက်', 'အရွယ်အစား'}
COLOR_NAMES = {'color', 'colour', 'အရောင်'}


class Conflict(APIException):
    status_code = 409
    default_detail = 'Catalog changed. Refresh and submit a new import.'


class CatalogImportPermission(BasePermission):
    def has_permission(self, request, view):
        schema = getattr(connection, 'schema_name', None)
        return bool(schema and schema != 'public'
                    and getattr(getattr(connection, 'tenant', None), 'schema_name', None) == schema
                    and request.user.is_authenticated and request.user.is_active
                    and request.user.role in ('ADMIN', 'WAREHOUSE'))


def require_admin(request):
    if request.user.role != 'ADMIN':
        raise PermissionDenied('Only an admin may approve or cancel product creation.')


def actor(request):
    return str(request.user.get_username())[:255]


def invalid(message):
    raise ValidationError({'detail': str(message)})


def identify(objects, value, label):
    matches = [obj for obj in objects if key(obj.name) == key(value)]
    if len(matches) != 1:
        raise FileProblem(f'{label} "{value}" must match one existing catalog entry. Check Brands & Categories / Variants.')
    return matches[0]


def choice(attribute, value, values):
    matches = [obj for obj in values.get(attribute.pk, []) if key(obj.value) == key(value)]
    if len(matches) != 1:
        raise FileProblem(f'Attribute "{attribute.name}" value "{value}" is missing or ambiguous. Set it up in Product Variant first.')
    return matches[0]


def resolve(sources, batch_id):
    brands = list(Brand.objects.all())
    categories = list(Category.objects.all())
    attributes = list(Attribute.objects.all())
    values = {}
    for v in AttributeValue.objects.all().iterator():
        values.setdefault(v.attribute_id, []).append(v)
    rows, groups, combinations, codes = [], {}, set(), {}
    for source in sources:
        try:
            brand = identify(brands, source['brand'], 'Brand')
            category = identify(categories, source['category'], 'Category')
            product_key = (brand.pk, category.pk, key(source['product_name']))
            group = (source['product_name'], source['description'])
            if product_key in groups and groups[product_key] != group:
                raise FileProblem('Use the same product name spelling and description for every variant of one product.')
            groups[product_key] = group
            choices = {}
            def add(attr, value):
                if attr.pk in choices:
                    raise FileProblem(f'Attribute "{attr.name}" is specified more than once.')
                choices[attr.pk] = (attr, choice(attr, value, values))
            for field, aliases in [('size', SIZE_NAMES), ('color', COLOR_NAMES)]:
                if source[field]:
                    matches = [a for a in attributes if key(a.name) in aliases]
                    if len(matches) != 1:
                        raise FileProblem(f'{field} attribute is missing or ambiguous. Use the exact configured name in attributes instead.')
                    add(matches[0], source[field])
            for name, value in source['attributes']:
                add(identify(attributes, name, 'Attribute'), value)
            variant_key = (product_key, tuple(sorted(v.pk for _, v in choices.values())))
            if variant_key in combinations:
                raise FileProblem('Duplicate variant for the same product and attribute combination.')
            combinations.add(variant_key)
            sku, barcode = generated_codes(source, batch_id)
            for code in {key(sku), key(barcode)}:
                if code in codes:
                    raise FileProblem(f'SKU or barcode duplicates row {codes[code]}.')
                codes[code] = source['row_number']
            rows.append({
                'source': source, 'row_number': source['row_number'],
                'product_name': source['product_name'], 'description': source['description'],
                'brand': brand.name, 'brand_id': brand.pk, 'category': category.name, 'category_id': category.pk,
                'attributes': [{'id': v.pk, 'name': a.name, 'value': v.value}
                               for _, (a, v) in sorted(choices.items())],
                'sku': sku, 'barcode': barcode,
                'cost_price': source['cost_price'], 'wholesale_price': source['wholesale_price'],
                'retail_price': source['retail_price'], 'warnings': warnings(source),
            })
        except FileProblem as exc:
            raise FileProblem(f"Row {source['row_number']}: {exc}") from None

    brand_ids, category_ids = {g[0] for g in groups}, {g[1] for g in groups}
    # Archived products count as duplicates as well. Scope the scan to relevant brands/categories.
    for bid, cid, name in Product.objects.filter(brand_id__in=brand_ids, category_id__in=category_ids).values_list(
            'brand_id', 'category_id', 'name').iterator():
        if (bid, cid, key(name)) in groups:
            raise FileProblem(f'Product "{name}" already exists (including archived records). Use the existing catalog; this module never updates products.')
    # A code must not collide with either SKU or barcode, even across those two fields.
    for sku, barcode in ProductVariant.objects.values_list('sku', 'barcode').iterator():
        for code in (sku, barcode):
            if code and key(code) in codes:
                raise FileProblem(f'Row {codes[key(code)]}: SKU or barcode already exists in this business.')
    return rows


def digest(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def summarize(b, request, detail=False):
    data = {
        'id': str(b.pk), 'reference': b.reference, 'status': b.status,
        'row_count': len(b.rows),
        'product_count': len({(r['brand_id'], r['category_id'], key(r['product_name'])) for r in b.rows}),
        'submitted_by': b.submitted_by, 'submitted_at': b.submitted_at,
        'resolved_by': b.resolved_by, 'resolved_at': b.resolved_at,
        'source_name': b.source_name, 'resolution_note': b.resolution_note,
        'can_approve': request.user.role == 'ADMIN' and b.status == Batch.Status.REVIEW,
    }
    if detail:
        admin = request.user.role == 'ADMIN'
        data['rows'] = [{k: v for k, v in r.items() if k != 'source' and
                         (admin or k not in ('cost_price', 'warnings'))} for r in b.rows]
        data['review_version'] = b.review_version
        data['created_rows'] = b.created_rows
    return data


def accessible(request):
    qs = Batch.objects.all()
    if request.user.role != 'ADMIN':
        qs = qs.filter(submitted_by_id=str(request.user.pk))
    return qs


def catalog_attributes():
    # All queries use the authenticated request's tenant schema. Never silently
    # omit definitions when generating templates.
    attrs = list(Attribute.objects.order_by('name', 'pk')[:MAX_DYNAMIC_ATTRIBUTES + 1])
    columns = dynamic_columns(a.name for a in attrs)
    return attrs, columns


@api_view(['GET'])
@permission_classes([CatalogImportPermission])
def options(request):
    try:
        attrs, columns = catalog_attributes()
    except FileProblem as exc:
        invalid(exc)
    # Bounded values for human reference; validation resolves actual values.
    response = Response({
        'brands': list(Brand.objects.order_by('name').values_list('name', flat=True)[:1000]),
        'categories': list(Category.objects.order_by('name').values_list('name', flat=True)[:1000]),
        'attributes': [{'name': a.name, 'column': header,
                        'values': list(a.values.order_by('value', 'pk').values_list('value', flat=True)[:200])}
                       for a, (header, _) in zip(attrs, columns)],
    })
    response['Cache-Control'] = 'private, no-store'
    return response


@api_view(['GET'])
@permission_classes([CatalogImportPermission])
def download_template(request):
    kind = request.query_params.get('kind', 'xlsx')
    try:
        attrs, _ = catalog_attributes()
        raw = template(kind, [a.name for a in attrs])
    except FileProblem as exc:
        invalid(exc)
    response = HttpResponse(raw, content_type='text/csv; charset=utf-8' if kind == 'csv'
                            else 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="new-products.{kind}"'
    response['Cache-Control'] = 'private, no-store'
    return response


@api_view(['GET', 'POST'])
@permission_classes([CatalogImportPermission])
def batches(request):
    if request.method == 'GET':
        qs = accessible(request)
        q = request.query_params.get('reference', '').strip()[:80]
        if q:
            qs = qs.filter(reference__icontains=q)
        return Response([summarize(b, request) for b in qs[:100]])
    file = request.FILES.get('file')
    if not file or file.size > MAX_FILE:
        invalid('Choose an Excel or CSV file up to 2 MB.')
    try:
        ref = reference(request.data.get('reference'))
        raw = file.read(MAX_FILE + 1)
        attrs, _ = catalog_attributes()
        source = parse(raw, file.name, [a.name for a in attrs])
        batch_id = uuid.uuid4()
        rows = resolve(source, batch_id)
    except FileProblem as exc:
        invalid(exc)
    try:
        with transaction.atomic():
            b = Batch.objects.create(id=batch_id, reference=ref, rows=rows, review_version=digest(rows),
                                     source_sha256=hashlib.sha256(raw).hexdigest(),
                                     source_name=PurePath(file.name).name[:255], submitted_by=actor(request),
                                     submitted_by_id=str(request.user.pk))
    except IntegrityError:
        raise Conflict('This reference is already in use. Open the existing batch or use a new reference.') from None
    return Response(summarize(b, request, True), status=201)


@api_view(['GET'])
@permission_classes([CatalogImportPermission])
def detail(request, batch_id):
    return Response(summarize(get_object_or_404(accessible(request), pk=batch_id), request, True))


def lock_catalog():
    # Short PostgreSQL table locks prohibit concurrent catalog writes during the
    # duplicate check and creation, including through the existing manual APIs.
    # They are tenant-local and allow ordinary catalog reads.
    tables = ', '.join(connection.ops.quote_name(m._meta.db_table)
                       for m in (Brand, Category, Attribute, AttributeValue, Product, ProductVariant))
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout = '5s'")
        cursor.execute(f'LOCK TABLE {tables} IN SHARE ROW EXCLUSIVE MODE')


@api_view(['POST'])
@permission_classes([CatalogImportPermission])
def approve(request, batch_id):
    require_admin(request)
    if not isinstance(request.data, dict) or request.data.get('confirmed') is not True:
        invalid('Explicit admin confirmation is required.')
    try:
        with transaction.atomic():
            b = get_object_or_404(Batch.objects.select_for_update(), pk=batch_id)
            if request.data.get('review_version') != b.review_version:
                raise Conflict('Review version changed. Reopen the batch.')
            if b.status == Batch.Status.CREATED:
                return Response(summarize(b, request, True))
            if b.status != Batch.Status.REVIEW:
                raise Conflict('This batch is no longer awaiting approval.')
            lock_catalog()
            try:
                rows = resolve([r['source'] for r in b.rows], b.pk)
            except FileProblem as exc:
                raise Conflict(str(exc)) from None
            if digest(rows) != b.review_version:
                raise Conflict('Catalog options changed after upload. Cancel this batch and submit a new one.')
            groups = {}
            def group(r):
                return (r['brand_id'], r['category_id'], key(r['product_name']))
            for r in rows:
                g = group(r)
                if g not in groups:
                    groups[g] = Product(brand_id=r['brand_id'], category_id=r['category_id'],
                                        name=r['product_name'], description=r['description'])
            Product.objects.bulk_create(list(groups.values()))
            variants = [ProductVariant(product_id=groups[group(r)].pk, sku=r['sku'], barcode=r['barcode'],
                                       cost_price=r['cost_price'], wholesale_price=r['wholesale_price'],
                                       retail_price=r['retail_price']) for r in rows]
            ProductVariant.objects.bulk_create(variants)
            through = ProductVariant.attribute_values.through
            through.objects.bulk_create([through(productvariant_id=v.pk, attributevalue_id=a['id'])
                                         for v, r in zip(variants, rows) for a in r['attributes']])
            b.created_rows = [{'product_id': v.product_id, 'variant_id': v.pk, 'sku': v.sku,
                               'barcode': v.barcode} for v in variants]
            b.status = Batch.Status.CREATED
            b.resolved_by = actor(request)
            b.resolved_by_id = str(request.user.pk)
            b.resolved_at = timezone.now()
            b.save(update_fields=['created_rows', 'status', 'resolved_by', 'resolved_by_id', 'resolved_at'])
            return Response(summarize(b, request, True))
    except IntegrityError:
        raise Conflict('Catalog conflict. No products were created; check duplicate codes and resubmit.') from None
    except OperationalError:
        raise Conflict('Could not confirm approval (catalog may be busy). Refresh the batch before retrying.') from None


@api_view(['POST'])
@permission_classes([CatalogImportPermission])
def cancel(request, batch_id):
    require_admin(request)
    if not isinstance(request.data, dict) or request.data.get('confirmed') is not True:
        invalid('Explicit confirmation is required.')
    try:
        if not isinstance(request.data.get('reason'), str):
            raise FileProblem('Enter a reason.')
        reason = text_value(request.data['reason'], 500, True)
    except FileProblem as exc:
        invalid(exc)
    with transaction.atomic():
        b = get_object_or_404(Batch.objects.select_for_update(), pk=batch_id)
        if b.status != Batch.Status.REVIEW:
            raise Conflict('Only pending batches can be cancelled.')
        b.status = Batch.Status.CANCELLED
        b.resolved_by = actor(request)
        b.resolved_by_id = str(request.user.pk)
        b.resolved_at = timezone.now()
        b.resolution_note = reason
        b.save(update_fields=['status', 'resolved_by', 'resolved_by_id', 'resolved_at', 'resolution_note'])
    return Response(summarize(b, request, True))
