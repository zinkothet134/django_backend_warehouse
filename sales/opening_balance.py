"""Tenant-local opening balance, audit and query helpers."""
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import DecimalField, OuterRef, Sum, Subquery, Value, Q, F, Count, ExpressionWrapper
from django.db.models.functions import Coalesce
from django.utils import timezone
from django_tenants.utils import get_public_schema_name

from .models import Customer, OpeningBalanceEntry, OrderPayment
from .opening_math import ZERO, money, calculate


def tenant_only():
    if getattr(connection, "schema_name", None) in (None, get_public_schema_name()):
        raise PermissionDenied("Open the business tenant admin, not the public admin.")


def can_manage(user):
    return bool(getattr(connection, "schema_name", None) not in (None, get_public_schema_name())
        and user.is_authenticated and user.is_active and user.is_staff
        and (user.is_superuser or getattr(user, "role", None) == "ADMIN")
        and user.has_perm("sales.change_customer"))


def field():
    return DecimalField(max_digits=16, decimal_places=2)


def opening_due(customer_id):
    tenant_only()
    return OpeningBalanceEntry.objects.filter(customer_id=customer_id).aggregate(n=Sum("delta"))["n"] or ZERO


def with_customer_balances(queryset):
    """A scalar subquery avoids multiplying sales totals by ledger entries."""
    entries = (OpeningBalanceEntry.objects.filter(customer_id=OuterRef("pk"))
               .order_by().values("customer_id").annotate(n=Sum("delta")).values("n")[:1])
    completed = Q(order__status="COMPLETED")
    return queryset.annotate(
        total_orders=Count("order", filter=completed, distinct=True),
        total_spent=Coalesce(Sum("order__total_amount", filter=completed), Value(ZERO, output_field=field())),
        pos_outstanding_balance=Coalesce(Sum(ExpressionWrapper(
            F("order__total_amount") - F("order__return_allowance") - F("order__amount_paid") + F("order__refund_paid"),
            output_field=field()),
            filter=Q(order__status="COMPLETED", order__payment_status__in=["UNPAID", "PARTIAL"])),
            Value(ZERO, output_field=field())),
        opening_balance_due=Coalesce(Subquery(entries, output_field=field()), Value(ZERO, output_field=field())),
        unverified_order_count=Count("order", filter=Q(order__status="COMPLETED", order__payment_status="UNVERIFIED"), distinct=True),
    ).annotate(outstanding_balance=ExpressionWrapper(
        F("pos_outstanding_balance") + F("opening_balance_due"), output_field=field()))


def append_locked(customer, *, action, amount, expected_due, as_of, notes, actor,
                  reference, payment_method="", checkout_order=None):
    """All writers lock Customer first; caller must be in an atomic transaction."""
    tenant_only()
    if not connection.in_atomic_block:
        raise RuntimeError("An atomic customer lock is required.")
    notes = (notes or "").strip()
    if not notes or len(notes) > 2000:
        raise ValidationError("Enter a reference or reason (1–2000 characters).")
    if as_of is None or as_of > timezone.localdate():
        raise ValidationError("Date cannot be in the future.")
    if action == "PAYMENT":
        if not payment_method.strip() or len(payment_method) > 50 or payment_method.strip().upper() == "CREDIT":
            raise ValidationError("Select the actual payment method.")
        if as_of != timezone.localdate():
            raise ValidationError("Record actual cash received today; historical receipts belong in the paper balance.")
    elif payment_method or checkout_order is not None:
        raise ValidationError("An opening balance or correction is not a payment.")
    try:
        expected_due = money(expected_due)
        delta, after = calculate(expected_due, action, amount)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    prior = OpeningBalanceEntry.objects.filter(reference=reference).first()
    if prior:
        if (prior.customer_id == customer.pk and prior.before == expected_due and prior.after == after
                and prior.notes == notes and prior.as_of == as_of and prior.actor == actor
                and prior.payment_method == payment_method and prior.checkout_order_id == getattr(checkout_order, "pk", None)
                and (prior.kind == "PAYMENT") == (action == "PAYMENT")):
            return prior
        raise ValidationError("This reference was already used. Reload the customer.")
    if OrderPayment.objects.filter(client_reference=reference).exists():
        raise ValidationError("This payment reference was already used.")
    before = opening_due(customer.pk)
    if before != expected_due:
        raise ValidationError("Opening balance has changed. Reload and review it before submitting.")
    kind = "PAYMENT" if action == "PAYMENT" else (
        "CORRECTION" if OpeningBalanceEntry.objects.filter(customer=customer).exists() else "OPENING")
    return OpeningBalanceEntry.objects.create(
        customer=customer, kind=kind, before=before, delta=delta, after=after,
        as_of=as_of, notes=notes, actor=actor, reference=reference,
        payment_method=payment_method, checkout_order=checkout_order)


@transaction.atomic
def admin_change(customer_id, user, **data):
    if not can_manage(user):
        raise PermissionDenied("Business administrator required.")
    try:
        customer = Customer.objects.select_for_update(no_key=True).get(pk=customer_id)
    except Customer.DoesNotExist as exc:
        raise ValidationError("Customer no longer exists. Reload the customer list.") from exc
    return append_locked(customer, actor=str(user), **data)
