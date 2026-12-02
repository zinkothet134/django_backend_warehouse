# sales/urls.py
from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import OrderViewSet, CustomerViewSet, DashboardAnalyticsView

from .printing import QueueReceipt, ReceiptStatus, ClaimReceipt, FinishReceipt

router = DefaultRouter()
router.register(r'orders', OrderViewSet)
router.register(r'customers', CustomerViewSet, basename='customer')

urlpatterns = [
    path('orders/<int:order_id>/receipt-print/', QueueReceipt.as_view()),
    path('receipt-print/jobs/<int:job_id>/', ReceiptStatus.as_view()),
    path('receipt-print/agent/claim/', ClaimReceipt.as_view()),
    path('receipt-print/agent/<int:job_id>/finish/', FinishReceipt.as_view()),
    path('', include(router.urls)),
    path('dashboard/analytics/', DashboardAnalyticsView.as_view(), name='dashboard-analytics'),
]
