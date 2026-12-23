"""Tenant-local, authenticated catalog photos. Never touch stock or sales."""
import base64

from django.db import connection, transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from rest_framework.decorators import api_view, parser_classes, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from .models import Product, ProductPhoto
from .photo_files import PhotoProblem, prepare_product_photo


class ProductPhotoPermission(BasePermission):
    def has_permission(self, request, view):
        schema = getattr(connection, "schema_name", None)
        tenant = getattr(connection, "tenant", None)
        user = request.user
        if not (
            schema and schema != "public"
            and getattr(tenant, "schema_name", None) == schema
            and getattr(tenant, "pk", None) is not None
            and user.is_authenticated and user.is_active
        ):
            return False
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return user.role in ("ADMIN", "WAREHOUSE", "CASHIER", "SALES")
        return user.role == "ADMIN"


def no_cache(response):
    response["Cache-Control"] = "private, no-store, max-age=0"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@api_view(["GET"])
@permission_classes([ProductPhotoPermission])
def thumbnails(request):
    values = request.query_params.get("ids", "").split(",")
    if len(values) > 100 or any(not v.isascii() or not v.isdecimal() or len(v) > 18 or int(v) < 1 for v in values):
        raise ValidationError({"detail": "Provide at most 100 valid product IDs."})
    ids = {int(value) for value in values}
    # Fetch only thumbnails; do not load full-size binary fields or price data.
    records = ProductPhoto.objects.filter(
        product_id__in=ids, product__is_active=True
    ).values_list("product_id", "thumbnail_jpeg")
    return no_cache(Response({
        "photos": [
            {"product_id": pid, "jpeg": base64.b64encode(bytes(data)).decode("ascii")}
            for pid, data in records
        ]
    }))


@api_view(["GET", "PUT", "DELETE"])
@permission_classes([ProductPhotoPermission])
@parser_classes([MultiPartParser, FormParser])
def product_photo(request, product_id):
    # Product PK is resolved within the server-selected tenant only.
    if request.method == "GET":
        size = request.query_params.get("size", "full")
        if size not in ("full", "thumbnail"):
            raise ValidationError({"detail": "Use full or thumbnail size."})
        field = "image_jpeg" if size == "full" else "thumbnail_jpeg"
        photo = get_object_or_404(
            ProductPhoto.objects.only(field), product_id=product_id, product__is_active=True
        )
        return no_cache(HttpResponse(bytes(getattr(photo, field)), content_type="image/jpeg"))

    get_object_or_404(Product.objects.only("pk"), pk=product_id, is_active=True)
    if request.method == "PUT":
        files = request.FILES.getlist("image")
        if len(files) != 1:
            raise ValidationError({"detail": "Choose one image."})
        try:
            full, thumbnail = prepare_product_photo(files[0])
        except PhotoProblem as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        # Serialize replacement/removal for this product. No price or stock writes.
        with transaction.atomic():
            product = get_object_or_404(Product.objects.select_for_update(), pk=product_id, is_active=True)
            ProductPhoto.objects.update_or_create(
                product=product, defaults={"image_jpeg": full, "thumbnail_jpeg": thumbnail}
            )
        return no_cache(Response({"has_photo": True}))

    with transaction.atomic():
        product = get_object_or_404(Product.objects.select_for_update(), pk=product_id, is_active=True)
        ProductPhoto.objects.filter(product=product).delete()
    return no_cache(Response(status=204))
