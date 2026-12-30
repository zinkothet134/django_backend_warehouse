from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import SupplierViewSet, PurchaseOrderViewSet
from .replacements import SupplierReplacements
from .settlements import SupplierSettlements
from .receiving import PurchaseOrderReceiving
from .statement import SupplierStatement, SupplierProof, SupplierStatementChoices, SupplierSelectedStatement

from .payment_centre import SupplierPaymentCentre, SupplierBatchProof
from .payable_dashboard import SupplierPayableDashboard

router = DefaultRouter()
router.register(r'suppliers', SupplierViewSet, basename='supplier')
router.register(r'purchase-orders', PurchaseOrderViewSet, basename='purchase-order')

urlpatterns = [
    path("payable-dashboard/", SupplierPayableDashboard.as_view(), name="supplier-payable-dashboard"),
    path("suppliers/<int:supplier_id>/payment-centre/", SupplierPaymentCentre.as_view(), name="supplier-payment-centre"),
    path("suppliers/<int:supplier_id>/payment-centre/<int:batch_id>/proof/", SupplierBatchProof.as_view(), name="supplier-batch-proof"),
    path("suppliers/<int:supplier_id>/statement/choices/", SupplierStatementChoices.as_view(), name="supplier-statement-choices"),
    path("suppliers/<int:supplier_id>/statement/selected/", SupplierSelectedStatement.as_view(), name="supplier-statement-selected"),
    path("suppliers/<int:supplier_id>/statement/", SupplierStatement.as_view(), name="supplier-statement"),
    path("suppliers/<int:supplier_id>/statement/proofs/<str:kind>/<int:payment_id>/", SupplierProof.as_view(), name="supplier-payment-proof"),
    path("purchase-orders/<int:po_id>/receive/", PurchaseOrderReceiving.as_view(), name="purchase-order-receiving"),
    path('purchase-orders/<int:po_id>/claim-settlements/', SupplierSettlements.as_view(), name='supplier-claim-settlements'),
    path('purchase-orders/<int:po_id>/replacements/', SupplierReplacements.as_view(), name='supplier-replacements'),
    path('', include(router.urls)),
]