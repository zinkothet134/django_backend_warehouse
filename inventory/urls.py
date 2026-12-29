# inventory/urls.py
from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import WarehouseLocationViewSet, StockViewSet
from . import bulk_import

router = DefaultRouter()
router.register(r'locations', WarehouseLocationViewSet)
router.register(r'levels', StockViewSet)

urlpatterns = [
    path('bulk-import/locations/', bulk_import.locations),
    path('bulk-import/catalog/', bulk_import.catalog),
    path('bulk-import/catalog/bundle-sizes/', bulk_import.update_bundle_sizes),
    path('bulk-import/catalog/<int:variant_id>/prices/', bulk_import.update_catalog_prices),
    path('bulk-import/review/', bulk_import.review),
    path('bulk-import/batches/', bulk_import.batches),
    path('bulk-import/batches/<uuid:batch_id>/', bulk_import.batch_detail),
    path('bulk-import/batches/<uuid:batch_id>/template/', bulk_import.template),
    path('bulk-import/batches/<uuid:batch_id>/upload/', bulk_import.upload),
    path('bulk-import/batches/<uuid:batch_id>/post/', bulk_import.post_stock),
    path('bulk-import/batches/<uuid:batch_id>/cancel/', bulk_import.cancel),
    path('', include(router.urls)),
]
