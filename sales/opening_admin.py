"""Django admin screen for verified paper-ledger balances."""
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

from .models import OpeningBalanceEntry
from .opening_balance import admin_change, can_manage, with_customer_balances
from .opening_math import ZERO, MAX


class OpeningBalanceForm(forms.Form):
    action = forms.ChoiceField(label="Action / လုပ်ဆောင်ချက်", choices=[
        ("SET", "Set remaining paper-ledger balance / စာရင်းဟောင်း ကျန်ငွေသတ်မှတ်ရန်"),
        ("PAYMENT", "Record actual payment received / အမှန်တကယ် အကြွေးဆပ်ငွေ လက်ခံရန်"),
    ])
    amount = forms.DecimalField(label="Amount (MMK) / ပမာဏ (ကျပ်)", min_value=ZERO, max_value=MAX,
        max_digits=12, decimal_places=2,
        help_text="SET: enter the new remaining OLD balance, not the combined total. PAYMENT: enter actual money received.")
    as_of = forms.DateField(label="Paper balance date / payment date", widget=forms.DateInput(attrs={"type": "date"}))
    payment_method = forms.ChoiceField(label="Payment method (payment only)", required=False,
        choices=[("", "— Not a payment —"), ("CASH", "Cash"), ("BANK", "Bank transfer"), ("KPAY", "KPay"), ("AYA_PAY", "AYA Pay"), ("OTHER", "Other")])
    notes = forms.CharField(label="Paper ledger reference or reason / စာရင်းရည်ညွှန်းချက် သို့ အကြောင်းရင်း",
        max_length=2000, widget=forms.Textarea(attrs={"rows": 3}))
    confirmed = forms.BooleanField(label="I checked this customer and excluded debts already entered as POS sales. / ဖောက်သည်နှင့် စာရင်းကို စစ်ပြီးပါပြီ။")
    expected_due = forms.DecimalField(widget=forms.HiddenInput, max_digits=12, decimal_places=2, min_value=ZERO)
    reference = forms.UUIDField(widget=forms.HiddenInput)


class CustomerOpeningAdminMixin:
    def get_urls(self):
        return [
            path("<int:customer_id>/opening-balance/", self.admin_site.admin_view(self.opening_balance_view),
                name="sales_customer_opening_balance"),
        ] + super().get_urls()

    def get_queryset(self, request):
        return with_customer_balances(super().get_queryset(request))

    def get_readonly_fields(self, request, obj=None):
        fields = tuple(super().get_readonly_fields(request, obj))
        if obj is not None:
            fields += ("opening_balance_amount", "pos_due_amount", "total_due_amount")
            if can_manage(request.user):
                fields += ("opening_balance_link",)
        return fields

    @admin.display(description="Opening due (MMK)", ordering="opening_balance_due")
    def opening_balance_amount(self, obj):
        return f"{obj.opening_balance_due:,.2f}"

    @admin.display(description="POS due (MMK)", ordering="pos_outstanding_balance")
    def pos_due_amount(self, obj):
        return f"{obj.pos_outstanding_balance:,.2f}"

    @admin.display(description="Known total due (MMK)", ordering="outstanding_balance")
    def total_due_amount(self, obj):
        warning = " (unverified sales exist)" if obj.unverified_order_count else ""
        return f"{obj.outstanding_balance:,.2f}{warning}"

    @admin.display(description="Opening balance / စာရင်းဟောင်း ရရန်ငွေ")
    def opening_balance_link(self, obj):
        url = reverse("admin:sales_customer_opening_balance", args=[obj.pk], current_app=self.admin_site.name)
        return format_html('<a class="button" href="{}">Manage opening balance / ရရန်ငွေ ထည့်ရန်</a>', url)

    def opening_balance_view(self, request, customer_id):
        if not can_manage(request.user):
            raise PermissionDenied("Business administrator required.")
        customer = get_object_or_404(self.get_queryset(request), pk=customer_id)
        if not self.has_change_permission(request, customer):
            raise PermissionDenied
        initial = {"expected_due": customer.opening_balance_due, "reference": uuid4(),
                   "as_of": timezone.localdate(), "amount": customer.opening_balance_due}
        form = OpeningBalanceForm(request.POST or None, initial=initial)
        url = reverse("admin:sales_customer_opening_balance", args=[customer_id], current_app=self.admin_site.name)
        change_url = reverse("admin:sales_customer_change", args=[customer_id], current_app=self.admin_site.name)
        if request.method == "POST" and form.is_valid():
            data = dict(form.cleaned_data)
            data.pop("confirmed")
            try:
                admin_change(customer_id, request.user, **data)
            except ValidationError as exc:
                form.add_error(None, exc)
            except IntegrityError:
                form.add_error(None, "Conflicting balance record. Reload before retrying.")
            else:
                self.message_user(request, "Opening balance saved. Sales and stock unchanged.", messages.SUCCESS)
                return redirect(url)
        return TemplateResponse(request, "admin/sales/customer/opening_balance.html", {
            **self.admin_site.each_context(request), "title": "Opening balance / စာရင်းဟောင်း ရရန်ငွေ",
            "opts": self.model._meta, "original": customer, "form": form,
            "change_url": change_url, "reload_url": url,
            "entries": OpeningBalanceEntry.objects.filter(customer=customer).order_by("-id")[:100],
            "history_url": reverse("admin:sales_openingbalanceentry_changelist", current_app=self.admin_site.name) + f"?customer__id__exact={customer_id}",
        })


@admin.register(OpeningBalanceEntry)
class OpeningBalanceEntryAdmin(admin.ModelAdmin):
    list_display = ("id", "customer", "kind", "delta", "before", "after", "as_of", "actor", "created_at")
    list_filter = ("kind", "as_of", "payment_method")
    search_fields = ("customer__name", "customer__phone", "notes", "actor")
    readonly_fields = ("customer", "kind", "delta", "before", "after", "as_of", "notes", "actor",
                       "payment_method", "reference", "checkout_order", "created_at")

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
