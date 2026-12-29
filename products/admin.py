# products/admin.py
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from .models import Category, Brand, Product, ProductVariant, Attribute, AttributeValue

# --- 1. Basic Models ---
admin.site.register(Category)
admin.site.register(Brand)

# --- 2. Dynamic Attribute Management ---
class AttributeValueInline(admin.TabularInline):
    """Allows adding values (e.g., 'Red', 'Blue') directly inside the Attribute ('Color') screen."""
    model = AttributeValue
    extra = 1

@admin.register(Attribute)
class AttributeAdmin(admin.ModelAdmin):
    list_display = ('name',)
    search_fields = ('name',)
    inlines = [AttributeValueInline]

@admin.register(AttributeValue)
class AttributeValueAdmin(admin.ModelAdmin):
    list_display = ('attribute', 'value')
    list_filter = ('attribute',)
    # search_fields is strictly required here for 'autocomplete_fields' to work in ProductVariantInline
    search_fields = ('value',) 

# --- 3. Product & Variant Management ---
def can_set_bundle(request):
    return request.user.is_active and (request.user.is_superuser or getattr(request.user, "role", None) == "ADMIN")


class ProductVariantInline(admin.TabularInline):
    model = ProductVariant
    extra = 1
    # Replaces the clunky default ManyToMany UI with a sleek, searchable dropdown
    autocomplete_fields = ['attribute_values']

    def get_readonly_fields(self, request, obj=None):
        return super().get_readonly_fields(request, obj) + (() if can_set_bundle(request) else ("online_wholesale_pack_size",))

@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ('name', 'brand', 'category')
    search_fields = ('name',)
    list_filter = ('brand', 'category')
    inlines = [ProductVariantInline]

@admin.register(ProductVariant)
class ProductVariantAdmin(admin.ModelAdmin):
    """
    Providing a dedicated variant view is highly recommended. It allows store managers 
    to filter, search, and update prices for specific SKUs without opening the parent product.
    """
    list_display = ('sku', 'product', 'display_attributes', 'cost_price', 'wholesale_price', 'retail_price', 'online_wholesale_pack_size', 'is_active')
    list_filter = ('is_active', 'product__category', 'online_wholesale_pack_size')
    actions = ["pack_three", "pack_four", "pack_five", "pack_six", "pack_seven",
               "pack_eight", "pack_nine", "pack_ten", "pack_unconfigured"]

    def get_readonly_fields(self, request, obj=None):
        return super().get_readonly_fields(request, obj) + (() if can_set_bundle(request) else ("online_wholesale_pack_size",))

    def has_bundle_permission(self, request):
        return can_set_bundle(request) and self.has_change_permission(request)

    def _set_bundle(self, request, queryset, size):
        if not self.has_bundle_permission(request):
            raise PermissionDenied()
        count = queryset.update(online_wholesale_pack_size=size)
        self.message_user(request, f"{count} SKU(s): online wholesale bundle size set to {size}.")

    @admin.action(permissions=["bundle"], description="Set wholesale bundle: 4 pairs (၄ ရံ)")
    def pack_four(self, request, queryset):
        self._set_bundle(request, queryset, 4)

    @admin.action(permissions=["bundle"], description="Set wholesale bundle: 5 pairs (၅ ရံ)")
    def pack_five(self, request, queryset):
        self._set_bundle(request, queryset, 5)

    @admin.action(permissions=["bundle"], description="Set wholesale bundle: 6 pairs (၆ ရံ)")
    def pack_six(self, request, queryset):
        self._set_bundle(request, queryset, 6)

    @admin.action(permissions=["bundle"], description="Set wholesale bundle: 3 pairs")
    def pack_three(self, request, queryset):
        self._set_bundle(request, queryset, 3)

    @admin.action(permissions=["bundle"], description="Set wholesale bundle: 7 pairs")
    def pack_seven(self, request, queryset):
        self._set_bundle(request, queryset, 7)

    @admin.action(permissions=["bundle"], description="Set wholesale bundle: 8 pairs")
    def pack_eight(self, request, queryset):
        self._set_bundle(request, queryset, 8)

    @admin.action(permissions=["bundle"], description="Set wholesale bundle: 9 pairs")
    def pack_nine(self, request, queryset):
        self._set_bundle(request, queryset, 9)

    @admin.action(permissions=["bundle"], description="Set wholesale bundle: 10 pairs")
    def pack_ten(self, request, queryset):
        self._set_bundle(request, queryset, 10)

    @admin.action(permissions=["bundle"], description="Clear bundle size (disable online wholesale orders)")
    def pack_unconfigured(self, request, queryset):
        self._set_bundle(request, queryset, 0)

    search_fields = ('sku', 'barcode', 'product__name')
    
    # Creates a side-by-side selection box when editing a variant directly
    filter_horizontal = ('attribute_values',) 

    def display_attributes(self, obj):
        # Extracts all assigned attribute values to display them neatly in the admin list view
        return ", ".join([av.value for av in obj.attribute_values.all()])
    
    display_attributes.short_description = 'Attributes'