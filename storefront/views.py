from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.cache import patch_vary_headers
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView
from products.models import ProductPhoto

from .catalog import visible_products, search_products, with_catalog_data, project_product
from .models import ShopConfiguration
from .security import current_schema, exchange_code, wholesale_authorized, TOKEN_AGE_SECONDS


class ShopView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    renderer_classes = [JSONRenderer]
    parser_classes = [JSONParser]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        current_schema()
        self.config = ShopConfiguration.objects.filter(pk=1, enabled=True).first()
        if not self.config:
            raise NotFound("Shop unavailable.")

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "private, no-store, max-age=0"
        response["X-Content-Type-Options"] = "nosniff"
        patch_vary_headers(response, ["Authorization"])
        return response


class ShopInfo(ShopView):
    def get(self, request):
        wholesale = wholesale_authorized(request)
        products = visible_products(self.config)
        categories = products.filter(category__isnull=False).order_by("category__name", "category_id").values("category_id", "category__name").distinct()
        brands = products.filter(brand__isnull=False).order_by("brand__name", "brand_id").values("brand_id", "brand__name").distinct()
        return Response({
            "name": self.config.shop_name,
            "orders_enabled": self.config.orders_enabled,
            "contact_phone": self.config.contact_phone,
            "price_type": "wholesale" if wholesale else "retail",
            "categories": [{"id": row["category_id"], "name": row["category__name"]} for row in categories],
            "brands": [{"id": row["brand_id"], "name": row["brand__name"]} for row in brands],
        })


class ShopLoginThrottle(SimpleRateThrottle):
    scope = "shop_code_login"
    def get_rate(self):
        return "20/min"
    def get_cache_key(self, request, view):
        return f"shop_code_login:{current_schema()}:{self.get_ident(request)}"


class ShopLogin(ShopView):
    throttle_classes = [ShopLoginThrottle]
    def post(self, request):
        if not isinstance(request.data, dict):
            raise ValidationError("Provide a private wholesale access code.")
        token = exchange_code(request.data.get("code"))
        return Response({"token": token, "expires_in": TOKEN_AGE_SECONDS})


class ShopPagination(PageNumberPagination):
    page_size = 24
    page_size_query_param = None
    max_page_size = 24


def filter_id(request, name):
    value = request.query_params.get(name)
    if value is None or value == "":
        return None
    if not value.isascii() or not value.isdecimal() or len(value) > 18 or int(value) < 1:
        raise ValidationError({name: "Invalid filter."})
    return int(value)


class ShopProducts(ShopView):
    def get(self, request):
        wholesale = wholesale_authorized(request)
        search = request.query_params.get("search", "").strip()
        if len(search) > 120:
            raise ValidationError({"search": "Search must be 120 characters or fewer."})
        products = search_products(visible_products(self.config), search)
        for field in ("category", "brand"):
            value = filter_id(request, field)
            if value is not None:
                products = products.filter(**{field + "_id": value})
        products = with_catalog_data(products.order_by("-pk"))
        paginator = ShopPagination()
        rows = paginator.paginate_queryset(products, request)
        response = paginator.get_paginated_response([project_product(row, wholesale) for row in rows])
        response.data["price_type"] = "wholesale" if wholesale else "retail"
        return response


class ShopProduct(ShopView):
    def get(self, request, product_id):
        wholesale = wholesale_authorized(request)
        product = get_object_or_404(with_catalog_data(visible_products(self.config)), pk=product_id)
        return Response({"price_type": "wholesale" if wholesale else "retail", "product": project_product(product, wholesale)})


class ShopPhoto(ShopView):
    def get(self, request, product_id):
        product = get_object_or_404(visible_products(self.config).only("pk"), pk=product_id)
        size = request.query_params.get("size", "thumbnail")
        if size not in ("thumbnail", "full"):
            raise ValidationError({"size": "Use thumbnail or full."})
        field = "thumbnail_jpeg" if size == "thumbnail" else "image_jpeg"
        photo = get_object_or_404(ProductPhoto.objects.only(field), product_id=product.pk)
        return HttpResponse(bytes(getattr(photo, field)), content_type="image/jpeg")
