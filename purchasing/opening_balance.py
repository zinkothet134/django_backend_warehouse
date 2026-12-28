"""Tenant-local payable ledger. Reuse the exact Decimal customer balance rules."""
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import DecimalField, OuterRef, Prefetch, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from django_tenants.utils import get_public_schema_name

from .models import Supplier, SupplierOpeningBalanceEntry, PurchaseOrder
from sales.opening_math import ZERO, calculate, money

METHODS = ("CASH", "BANK", "KPAY", "AYA_PAY", "CARD", "OTHER")
PAYABLE_STATUSES = ("ORDERED", "RECEIVED")


def tenant_only():
    if getattr(connection, "schema_name", None) in (None, get_public_schema_name()):
        raise PermissionDenied("Open the business tenant, not the public admin.")


def can_manage(user):
    return bool(
        getattr(connection, "schema_name", None) not in (None, get_public_schema_name())
        and user.is_authenticated and user.is_active and user.is_staff
        and (user.is_superuser or getattr(user, "role", None) == "ADMIN")
        and user.has_perm("purchasing.change_supplier")
    )


def opening_due(supplier_id):
    tenant_only()
    return SupplierOpeningBalanceEntry.objects.filter(supplier_id=supplier_id).aggregate(n=Sum("delta"))["n"] or ZERO


def with_opening_balances(queryset):
    field = DecimalField(max_digits=20, decimal_places=2)
    ledger = (SupplierOpeningBalanceEntry.objects.filter(supplier_id=OuterRef("pk"))
              .order_by().values("supplier_id").annotate(n=Sum("delta")).values("n")[:1])
    orders = PurchaseOrder.objects.filter(status__in=PAYABLE_STATUSES).prefetch_related("items", "payments", "claim_settlements")
    return queryset.annotate(opening_balance_due=Coalesce(Subquery(ledger, output_field=field), Value(ZERO, output_field=field))).prefetch_related(
        Prefetch("purchase_orders", queryset=orders, to_attr="_payable_orders"))


def balances(supplier):
    # Prefetch prevents per-order query storms; each PO retains its own allowance/refund logic.
    opening = getattr(supplier, "opening_balance_due", None)
    if opening is None:
        opening = opening_due(supplier.pk)
    orders = getattr(supplier, "_payable_orders", None)
    if orders is None:
        orders = supplier.purchase_orders.filter(status__in=PAYABLE_STATUSES).prefetch_related("items", "payments", "claim_settlements")
    due, unknown = ZERO, 0
    for order in orders:
        if not order.payment_tracking_verified:
            unknown += 1
        else:
            due += order.balance_due
    return opening, due, opening + due, unknown


@transaction.atomic
def admin_change(supplier_id, user, *, action, amount, expected_due, as_of, notes, reference, payment_method=""):
    tenant_only()
    if not can_manage(user):
        raise PermissionDenied("Business administrator required.")
    try:
        supplier = Supplier.objects.select_for_update(no_key=True).get(pk=supplier_id)
    except Supplier.DoesNotExist as exc:
        raise ValidationError("Supplier no longer exists.") from exc
    notes = (notes or "").strip()
    if not notes or len(notes) > 2000:
        raise ValidationError("Enter a paper ledger reference or reason (1–2000 characters).")
    if as_of is None or as_of > timezone.localdate():
        raise ValidationError("Date cannot be in the future.")
    if action == "PAYMENT":
        if payment_method not in METHODS:
            raise ValidationError("Select the actual payment method.")
        if as_of != timezone.localdate():
            raise ValidationError("Record actual payments today. Historical payments belong in the remaining paper balance.")
    elif payment_method:
        raise ValidationError("An opening balance or correction is not a payment.")
    try:
        before = money(expected_due)
        delta, after = calculate(before, action, amount)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    actor = str(user)[:255]
    prior = SupplierOpeningBalanceEntry.objects.filter(reference=reference).first()
    if prior:
        if (prior.supplier_id == supplier.pk and prior.before == before and prior.after == after
                and prior.notes == notes and prior.as_of == as_of and prior.actor == actor
                and prior.payment_method == payment_method and (prior.kind == "PAYMENT") == (action == "PAYMENT")):
            return prior
        raise ValidationError("This reference was already used. Reload the supplier.")
    if opening_due(supplier.pk) != before:
        raise ValidationError("Opening balance has changed. Reload and review it before submitting.")
    kind = "PAYMENT" if action == "PAYMENT" else ("CORRECTION" if supplier.opening_entries.exists() else "OPENING")
    return SupplierOpeningBalanceEntry.objects.create(
        supplier=supplier, kind=kind, before=before, delta=delta, after=after,
        as_of=as_of, notes=notes, actor=actor, reference=reference, payment_method=payment_method)
