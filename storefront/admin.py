import uuid
from django import forms
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.cache import add_never_cache_headers

from .models import ShopConfiguration, WholesaleAccess
from .security import can_manage, rotate_code


class ShopAdminAccess:
    def has_module_permission(self, request):
        return can_manage(request) and super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return can_manage(request) and super().has_view_permission(request, obj)

    def has_add_permission(self, request):
        return can_manage(request) and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return can_manage(request) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return can_manage(request) and super().has_delete_permission(request, obj)


@admin.register(ShopConfiguration)
class ShopConfigurationAdmin(ShopAdminAccess, admin.ModelAdmin):
    list_display = ("shop_name", "enabled", "orders_enabled", "updated_at")
    fields = ("shop_name", "enabled", "orders_enabled", "contact_phone", "hidden_products", "updated_at")
    readonly_fields = ("updated_at",)
    filter_horizontal = ("hidden_products",)

    def has_add_permission(self, request):
        return super().has_add_permission(request) and not ShopConfiguration.objects.exists()

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        field = super().formfield_for_manytomany(db_field, request, **kwargs)
        if db_field.name == "hidden_products" and field is not None:
            field.label_from_instance = lambda obj: f"P-{obj.pk} · {obj.name}"
        return field


class WholesaleForm(forms.ModelForm):
    rotate_access_code = forms.BooleanField(required=False, label="Generate new access code",
        help_text="A new code revokes all previous codes and sessions. After saving, a private copy screen opens.")

    class Meta:
        model = WholesaleAccess
        fields = ("customer", "approved")


@admin.register(WholesaleAccess)
class WholesaleAccessAdmin(ShopAdminAccess, admin.ModelAdmin):
    form = WholesaleForm
    list_display = ("customer", "approved", "updated_at")
    list_filter = ("approved",)
    search_fields = ("customer__name", "customer__phone")
    fields = ("customer", "approved", "rotate_access_code", "created_at", "updated_at")
    readonly_fields = ("created_at", "updated_at")
    autocomplete_fields = ("customer",)

    def get_readonly_fields(self, request, obj=None):
        return self.readonly_fields + (("customer",) if obj else ())

    @transaction.atomic
    def save_model(self, request, obj, form, change):
        if not can_manage(request):
            raise PermissionDenied()
        code = None
        prior = WholesaleAccess.objects.select_for_update().get(pk=obj.pk) if change else None
        if prior is not None:
            # Never restore stale credentials when another administrator rotates a code.
            obj.code_digest = prior.code_digest
            obj.version = prior.version
            obj.customer_id = prior.customer_id
        if not change or form.cleaned_data.get("rotate_access_code"):
            code = rotate_code(obj)
        elif obj.approved != prior.approved:
            obj.version = uuid.uuid4()
        super().save_model(request, obj, form, change)
        if code:
            # Pass the plaintext only within this request. Never put it in the
            # messages framework, session, database, redirect URL or audit log.
            request._storefront_new_access_code = code

    def _show_new_code(self, request, obj, normal_response):
        code = getattr(request, "_storefront_new_access_code", None)
        if not code:
            return normal_response
        del request._storefront_new_access_code

        # Follow Django's standard Save / Save and continue / Save and add
        # another destination when the operator has finished copying the code.
        continue_url = normal_response.get("Location") or reverse(
            f"{self.admin_site.name}:storefront_wholesaleaccess_change",
            args=[obj.pk],
        )
        context = {
            **self.admin_site.each_context(request),
            "title": "Wholesale access code",
            "opts": self.model._meta,
            "original": obj,
            "customer_name": str(obj.customer.name),
            "access_code": code,
            "approved": obj.approved,
            "continue_url": continue_url,
        }
        response = TemplateResponse(
            request, "storefront/admin/access_code.html", context
        )
        # This is the response to the saving POST, not a reusable reveal URL.
        add_never_cache_headers(response)
        response["Referrer-Policy"] = "no-referrer"
        return response

    def response_add(self, request, obj, post_url_continue=None):
        response = super().response_add(request, obj, post_url_continue)
        return self._show_new_code(request, obj, response)

    def response_change(self, request, obj):
        response = super().response_change(request, obj)
        return self._show_new_code(request, obj, response)
