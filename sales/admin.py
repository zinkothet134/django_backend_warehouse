from django.contrib import admin
from .models import Customer, Order, OrderItem, OrderPayment
from .opening_admin import CustomerOpeningAdminMixin


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    can_delete = False
    fields = ("variant", "quantity", "price_at_sale", "cost_at_sale")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


class OrderPaymentInline(admin.TabularInline):
    model = OrderPayment
    extra = 0
    can_delete = False
    fields = ("amount", "payment_method", "source", "received_by", "notes", "created_at")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = (
        "id", "customer_name", "order_type", "total_amount", "amount_paid",
        "payment_status", "payment_due_date", "created_at",
    )
    list_filter = ("order_type", "status", "payment_status")
    search_fields = ("customer_name", "cashier")
    readonly_fields = (
        "customer", "customer_name", "order_type", "payment_method", "status",
        "total_amount", "delivery_fee", "amount_paid", "return_allowance", "refund_paid", "payment_status", "payment_due_date",
        "payment_notes", "cashier", "created_at",
    )
    inlines = (OrderItemInline, OrderPaymentInline)

    def has_add_permission(self, request):
        # New orders must pass through stock deduction / payment recording.
        return False

    def has_delete_permission(self, request, obj=None):
        # A deletion would remove financial history without reversing stock.
        return False


@admin.register(OrderItem)
class OrderItemAdmin(admin.ModelAdmin):
    list_display = ("id", "order", "variant", "quantity", "price_at_sale")
    readonly_fields = ("order", "variant", "quantity", "price_at_sale", "cost_at_sale")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(OrderPayment)
class OrderPaymentAdmin(admin.ModelAdmin):
    list_display = ("id", "order", "amount", "payment_method", "source", "created_at")
    readonly_fields = (
        "order", "amount", "payment_method", "notes", "received_by",
        "source", "client_reference", "created_at",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Customer)
class CustomerAdmin(CustomerOpeningAdminMixin, admin.ModelAdmin):
    list_display = ("id", "name", "email", "phone", "opening_balance_amount", "pos_due_amount", "total_due_amount", "created_at")
    search_fields = ("name", "email", "phone")


from .models import ReceiptPrintJob

@admin.register(ReceiptPrintJob)
class ReceiptPrintJobAdmin(admin.ModelAdmin):
    list_display = ('id', 'document_kind', 'order', 'printer', 'state', 'created_at', 'claimed_at')
    list_filter = ('state', 'document_kind')
    readonly_fields = ('document_kind', 'order', 'printer', 'request_id', 'payload', 'state', 'detail', 'created_at', 'claimed_at')
    def has_add_permission(self, request):
        return False
    def has_delete_permission(self, request, obj=None):
        return False


from .models import CustomerReturnSettlement

@admin.register(CustomerReturnSettlement)
class CustomerReturnSettlementAdmin(admin.ModelAdmin):
    list_display = ('id', 'customer_return', 'allowance', 'debt_reduction', 'refund_amount', 'refund_method', 'created_at')
    readonly_fields = ('customer_return', 'request_id', 'allowance', 'debt_reduction', 'refund_amount', 'refund_method', 'notes', 'approved_by', 'created_at')
    list_filter = ('refund_method', 'created_at')
    def has_add_permission(self, request):
        return False
    def has_change_permission(self, request, obj=None):
        return False
    def has_delete_permission(self, request, obj=None):
        return False
