"""Read-only, admin-only export of the selected tenant's catalog prices."""
from django.db import connection
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import BasePermission

from .models import ProductVariant
from .price_export_files import MAX_ROWS, PriceExportLimit, price_workbook


class PriceExportPermission(BasePermission):
    def has_permission(self, request, view):
        schema = getattr(connection, "schema_name", None)
        tenant = getattr(connection, "tenant", None)
        user = request.user
        return bool(
            schema and schema != "public"
            and getattr(tenant, "schema_name", None) == schema
            and getattr(tenant, "pk", None) is not None
            and user.is_authenticated and user.is_active and user.role == "ADMIN"
        )


def catalog_rows(queryset, language):
    for variant in queryset.iterator(chunk_size=500):
        choices = sorted(
            variant.attribute_values.all(),
            key=lambda choice: (choice.attribute.name.casefold(), choice.value.casefold(), choice.pk),
        )
        description = "; ".join(f"{choice.attribute.name}: {choice.value}" for choice in choices)
        yield (
            variant.product.name, f"P-{variant.product_id}", variant.sku,
            description or ("ပုံမှန်" if language == "my" else "Standard"),
            variant.cost_price, variant.wholesale_price, variant.retail_price,
        )


@api_view(["GET"])
@permission_classes([PriceExportPermission])
def download_price_list(request):
    language = request.query_params.get("lang", "en")
    if language not in ("en", "my"):
        raise ValidationError({"detail": "Unsupported export language."})
    # Tenant comes only from authenticated API host/schema, not query params.
    # Archived products and inactive variants are intentionally excluded.
    variants = (
        ProductVariant.objects.filter(product__is_active=True, is_active=True)
        .select_related("product")
        .prefetch_related("attribute_values__attribute")
        .order_by("product__name", "product_id", "sku", "id")
    )
    if variants.count() > MAX_ROWS:
        raise ValidationError({"detail": "Price list exceeds the export limit.", "code": "price_export_limit"})
    try:
        workbook = price_workbook(catalog_rows(variants, language), language)
    except PriceExportLimit:
        raise ValidationError({"detail": "Price list exceeds the export limit.", "code": "price_export_limit"})
    response = HttpResponse(
        workbook,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="chue-price-list-{timezone.localdate():%Y-%m-%d}.xlsx"'
    response["Cache-Control"] = "private, no-store, max-age=0"
    response["Pragma"] = "no-cache"
    return response
