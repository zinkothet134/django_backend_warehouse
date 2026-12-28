from django.contrib import admin
from .models import (
    Supplier, PurchaseOrder, PurchaseOrderItem,
    SupplierPayment, SupplierReturnRequest, SupplierReturnDispatch,
)

from .opening_admin import SupplierOpeningAdminMixin


@admin.register(Supplier)
class SupplierAdmin(SupplierOpeningAdminMixin, admin.ModelAdmin):
    list_display = ("name", "phone", "opening_balance_amount", "po_due_amount", "total_due_amount")
    search_fields = ("name", "phone", "email")

admin.site.register(PurchaseOrder)
admin.site.register(PurchaseOrderItem)


@admin.register(SupplierPayment)
class SupplierPaymentAdmin(admin.ModelAdmin):
    list_display = (
        "id", "purchase_order", "amount", "method", "paid_on",
        "reference", "is_opening_record", "created_at",
    )
    list_filter = ("method", "is_opening_record")
    search_fields = ("reference", "purchase_order__id")

    def has_add_permission(self, request):
        return False  # Use audited purchasing API instead.

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SupplierReturnRequest)
class SupplierReturnRequestAdmin(admin.ModelAdmin):
    list_display = (
        "id", "purchase_order", "purchase_order_item", "quantity",
        "reason", "status", "created_at",
    )
    list_filter = ("status", "reason")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SupplierReturnDispatch)
class SupplierReturnDispatchAdmin(admin.ModelAdmin):
    list_display = (
        "id", "return_request", "stock", "quantity", "processed_by", "processed_at",
    )
    list_filter = ("processed_at",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
