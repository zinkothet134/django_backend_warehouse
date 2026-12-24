# products/urls.py
from django.urls import path, include
from rest_framework.routers import DefaultRouter
from . import bulk_product_import, name_update
from . import photo_views
from .price_export import download_price_list
from .views import CategoryViewSet, BrandViewSet, ProductViewSet, ProductVariantViewSet, AttributeViewSet, AttributeValueViewSet

# The router automatically generates standard RESTful URLs for our viewsets
router = DefaultRouter()
router.register(r'categories', CategoryViewSet)
router.register(r'brands', BrandViewSet)
router.register(r'catalog', ProductViewSet, basename='catalog')
router.register(r'variants', ProductVariantViewSet, basename='variants')

# 🌟 Register the new attribute endpoints
router.register(r'attributes', AttributeViewSet)
router.register(r'attribute-values', AttributeValueViewSet)

urlpatterns = [
    path('price-list/export/', download_price_list, name='product-price-list-export'),
    path('name-update/template/', name_update.template),
    path('name-update/batches/', name_update.batches),
    path('name-update/batches/<uuid:batch_id>/', name_update.detail),
    path('name-update/batches/<uuid:batch_id>/approve/', name_update.approve),
    path('name-update/batches/<uuid:batch_id>/cancel/', name_update.cancel),
    path('bulk-create/options/', bulk_product_import.options),
    path('bulk-create/template/', bulk_product_import.download_template),
    path('bulk-create/batches/', bulk_product_import.batches),
    path('bulk-create/batches/<uuid:batch_id>/', bulk_product_import.detail),
    path('bulk-create/batches/<uuid:batch_id>/approve/', bulk_product_import.approve),
    path('bulk-create/batches/<uuid:batch_id>/cancel/', bulk_product_import.cancel),
    path('photos/thumbnails/', photo_views.thumbnails, name='product-photo-thumbnails'),
    path('catalog/<int:product_id>/photo/', photo_views.product_photo, name='product-photo'),
    path('', include(router.urls)),
]
