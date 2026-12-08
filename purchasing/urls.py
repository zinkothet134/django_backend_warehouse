from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import SupplierViewSet, PurchaseOrderViewSet
from .replacements import SupplierReplacements
from .settlements import SupplierSettlements
from .receiving import PurchaseOrderReceiving

router = DefaultRouter()
router.register(r'suppliers', SupplierViewSet, basename='supplier')
router.register(r'purchase-orders', PurchaseOrderViewSet, basename='purchase-order')

urlpatterns = [
    path("purchase-orders/<int:po_id>/receive/", PurchaseOrderReceiving.as_view(), name="purchase-order-receiving"),
    path('purchase-orders/<int:po_id>/claim-settlements/', SupplierSettlements.as_view(), name='supplier-claim-settlements'),
    path('purchase-orders/<int:po_id>/replacements/', SupplierReplacements.as_view(), name='supplier-replacements'),
    path('', include(router.urls)),
]