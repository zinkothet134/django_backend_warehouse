# sales/urls.py
from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import OrderViewSet, CustomerViewSet, DashboardAnalyticsView

from .returns import CustomerReturns, DispatchCustomerReturn
from .exchanges import ProductExchanges, ExchangeOptions
from .returns_centre import ReturnsCentre
from .returns_analytics import ReturnsAnalytics
from .settlements import ReturnSettlements
from .vouchers import QueueVoucher
from .printing import QueueReceipt, ReceiptStatus, ClaimReceipt, FinishReceipt

from .order_actions import SalesOrderActions, DraftList, DraftDetail, DraftCheckout
from .native_printing import NativeReceipt
from .native_vouchers import NativeVoucher
from .printing import ReceiptBalance
router = DefaultRouter()
router.register(r'orders', OrderViewSet)
router.register(r'customers', CustomerViewSet, basename='customer')

urlpatterns = [
    path("orders/<int:order_id>/actions/", SalesOrderActions.as_view()),
    path("cart-drafts/", DraftList.as_view()),
    path("cart-drafts/<uuid:draft_id>/", DraftDetail.as_view()),
    path("cart-drafts/<uuid:draft_id>/checkout/", DraftCheckout.as_view()),
    path("orders/<int:order_id>/return-settlements/", ReturnSettlements.as_view()),
    path("vouchers/<str:kind>/<int:record_id>/print/", QueueVoucher.as_view()),
    path("returns-centre/", ReturnsCentre.as_view()),
    path("returns-analytics/", ReturnsAnalytics.as_view()),
    path("orders/<int:order_id>/exchanges/", ProductExchanges.as_view()),
    path("orders/<int:order_id>/returns/<int:return_id>/exchange-options/", ExchangeOptions.as_view()),
    path("orders/<int:order_id>/returns/", CustomerReturns.as_view()),
    path("orders/<int:order_id>/returns/<int:return_id>/dispatch/", DispatchCustomerReturn.as_view()),
    path('orders/<int:order_id>/receipt-print/', QueueReceipt.as_view()),
    path('receipt-print/jobs/<int:job_id>/', ReceiptStatus.as_view()),
    path('receipt-print/agent/claim/', ClaimReceipt.as_view()),
    path('receipt-print/agent/<int:job_id>/finish/', FinishReceipt.as_view()),
    path(
    "orders/<int:order_id>/native-receipt/",
    NativeReceipt.as_view()
),
path(
    "vouchers/<str:kind>/<int:record_id>/native-print/",
    NativeVoucher.as_view(),
),
path(
    "orders/<int:order_id>/receipt-balance/",
    ReceiptBalance.as_view(),
),
    path('', include(router.urls)),
    path('dashboard/analytics/', DashboardAnalyticsView.as_view(), name='dashboard-analytics'),
]
