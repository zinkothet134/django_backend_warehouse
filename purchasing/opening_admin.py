"""Audited paper-ledger entry and actual payment screen in Django Admin."""
from uuid import uuid4

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html

from .models import SupplierOpeningBalanceEntry
from .opening_balance import admin_change, balances, can_manage, with_opening_balances
from sales.opening_math import ZERO, MAX


class SupplierOpeningBalanceForm(forms.Form):
    action = forms.ChoiceField(label="Action / လုပ်ဆောင်ချက်", choices=[
        ("SET", "Set remaining paper-ledger payable / စာရင်းဟောင်း ပေးရန်ကျန်ငွေ သတ်မှတ်ရန်"),
        ("PAYMENT", "Record actual payment to supplier / ပေးသွင်းသူအား အကြွေးဆပ်ငွေ မှတ်တမ်းတင်ရန်"),
    ])
    amount = forms.DecimalField(label="Amount (MMK) / ပမာဏ (ကျပ်)", min_value=ZERO, max_value=MAX,
        max_digits=12, decimal_places=2,
        help_text="SET: enter remaining OLD debt only, excluding POS purchase orders. PAYMENT: enter money actually paid today.")
    as_of = forms.DateField(label="Paper balance date / payment date", widget=forms.DateInput(attrs={"type": "date"}))
    payment_method = forms.ChoiceField(label="Payment method (payment only) / ငွေပေးချေနည်း", required=False,
        choices=[("", "— Not a payment —"), ("CASH", "Cash"), ("BANK", "Bank transfer"), ("KPAY", "KPay"), ("AYA_PAY", "AYA Pay"), ("CARD", "Card"), ("OTHER", "Other")])
    notes = forms.CharField(label="Paper ledger reference or reason / စာရင်းရည်ညွှန်းချက် သို့မဟုတ် အကြောင်းရင်း",
        max_length=2000, widget=forms.Textarea(attrs={"rows": 3}))
    confirmed = forms.BooleanField(label="I checked this supplier, excluded debts already entered as POs, and verified the amount. / ပေးသွင်းသူနှင့် စာရင်းစစ်ပြီးပါပြီ။")
    expected_due = forms.DecimalField(widget=forms.HiddenInput, max_digits=12, decimal_places=2, min_value=ZERO)
    reference = forms.UUIDField(widget=forms.HiddenInput)


class SupplierOpeningAdminMixin:
    def get_urls(self):
        return [path("<int:supplier_id>/opening-balance/", self.admin_site.admin_view(self.opening_balance_view),
                     name="purchasing_supplier_opening_balance")] + super().get_urls()

    def get_queryset(self, request):
        return with_opening_balances(super().get_queryset(request))

    def get_readonly_fields(self, request, obj=None):
        fields = tuple(super().get_readonly_fields(request, obj))
        if obj is not None:
            fields += ("opening_balance_amount", "po_due_amount", "total_due_amount")
            if can_manage(request.user):
                fields += ("opening_balance_link",)
        return fields

    def _balance_snapshot(self, obj):
        if not hasattr(obj, "_admin_balance_snapshot"):
            obj._admin_balance_snapshot = balances(obj)
        return obj._admin_balance_snapshot

    @admin.display(description="Opening payable (MMK)", ordering="opening_balance_due")
    def opening_balance_amount(self, obj):
        return f"{self._balance_snapshot(obj)[0]:,.2f}"

    @admin.display(description="PO payable (MMK)")
    def po_due_amount(self, obj):
        return f"{self._balance_snapshot(obj)[1]:,.2f}"

    @admin.display(description="Known total payable (MMK)")
    def total_due_amount(self, obj):
        _, _, total, unknown = self._balance_snapshot(obj)
        return f"{total:,.2f}" + (f" ({unknown} unverified POs excluded)" if unknown else "")

    @admin.display(description="Opening payable / စာရင်းဟောင်း ပေးရန်ငွေ")
    def opening_balance_link(self, obj):
        url = reverse("admin:purchasing_supplier_opening_balance", args=[obj.pk], current_app=self.admin_site.name)
        return format_html('<a class="button" href="{}">Manage opening balance / ပေးရန်ငွေ ထည့်ရန်</a>', url)

    def opening_balance_view(self, request, supplier_id):
        if not can_manage(request.user):
            raise PermissionDenied("Business administrator required.")
        supplier = get_object_or_404(self.get_queryset(request), pk=supplier_id)
        if not self.has_change_permission(request, supplier):
            raise PermissionDenied
        opening, po_due, total, unknown = self._balance_snapshot(supplier)
        initial = {"expected_due": opening, "reference": uuid4(), "as_of": timezone.localdate(), "amount": opening}
        form = SupplierOpeningBalanceForm(request.POST if request.method == "POST" else None, initial=initial)
        url = reverse("admin:purchasing_supplier_opening_balance", args=[supplier_id], current_app=self.admin_site.name)
        change_url = reverse("admin:purchasing_supplier_change", args=[supplier_id], current_app=self.admin_site.name)
        if request.method == "POST" and form.is_valid():
            data = dict(form.cleaned_data)
            data.pop("confirmed")
            try:
                admin_change(supplier_id, request.user, **data)
            except ValidationError as exc:
                form.add_error(None, exc)
            except IntegrityError:
                form.add_error(None, "Conflicting balance record. Reload before retrying.")
            else:
                self.message_user(request, "Supplier opening balance saved. Purchase orders and stock unchanged.", messages.SUCCESS)
                return redirect(url)
        return TemplateResponse(request, "admin/purchasing/supplier/opening_balance.html", {
            **self.admin_site.each_context(request),
            "title": "Supplier opening balance / စာရင်းဟောင်း ပေးရန်ငွေ",
            "opts": self.model._meta, "original": supplier, "form": form, "opening": opening,
            "po_due": po_due, "total_payable": total, "unknown": unknown,
            "change_url": change_url, "reload_url": url,
            "entries": supplier.opening_entries.all()[:100],
            "history_url": reverse("admin:purchasing_supplieropeningbalanceentry_changelist", current_app=self.admin_site.name) + f"?supplier__id__exact={supplier_id}",
        })


@admin.register(SupplierOpeningBalanceEntry)
class SupplierOpeningBalanceEntryAdmin(admin.ModelAdmin):
    list_display = ("id", "supplier", "kind", "delta", "before", "after", "as_of", "actor", "created_at")
    list_filter = ("kind", "as_of", "payment_method")
    search_fields = ("supplier__name", "notes", "actor")
    readonly_fields = ("supplier", "kind", "delta", "before", "after", "as_of", "notes", "actor", "payment_method", "reference", "created_at")

    def has_module_permission(self, request):
        return can_manage(request.user)

    def has_view_permission(self, request, obj=None):
        return can_manage(request.user)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
