"""Live receivables summary. Never changes an order or payment."""
from decimal import Decimal
from django.db.models import Q
from django.utils import timezone
from .models import Order, Customer
from .opening_balance import opening_due

ZERO = Decimal("0.00")

def summarize(order, others, duplicate_profiles=False, as_of=None, opening=ZERO):
    previous = newer = ZERO
    unknown = 0
    current = order.balance_due
    if current is None:
        unknown += 1
    for other in others:
        if other.pk == order.pk or other.status != "COMPLETED" or other.customer_id != order.customer_id:
            continue
        due = other.balance_due
        if due is None:
            unknown += 1
            continue
        if (other.created_at, other.pk) < (order.created_at, order.pk):
            previous += due
        else:
            newer += due
    known = opening + previous + newer + (current if current is not None else ZERO)
    linked = bool(order.customer_id)
    complete = linked and not unknown and not duplicate_profiles
    return {
        "status": "complete" if complete else "review_required" if linked else "unlinked",
        "previous_due": str(previous + opening) if linked else None,
        "previous_sales_due": str(previous) if linked else None,
        "opening_due": str(opening) if linked else None,
        "current_due": str(current) if current is not None else None,
        "newer_due": str(newer) if linked else None,
        "known_due": str(known) if linked else None,
        "total_due": str(known) if complete else None,
        "unverified_count": unknown,
        "duplicate_profiles": duplicate_profiles,
        "as_of": (as_of or timezone.now()).isoformat(),
    }

def customer_balance(order):
    if not order.customer_id:
        return summarize(order, ())
    customer = order.customer
    contacts = Q()
    phone = (customer.phone or "").strip()
    email = (customer.email or "").strip()
    if phone:
        contacts |= Q(phone=phone)
    if email and email.lower() != "default@gmail.com":
        contacts |= Q(email__iexact=email)
    duplicate = bool(contacts) and Customer.objects.filter(contacts).exclude(pk=customer.pk).exists()
    others = Order.objects.filter(customer_id=order.customer_id, status="COMPLETED").exclude(pk=order.pk).only(
        "id", "customer_id", "status", "created_at", "total_amount", "amount_paid",
        "return_allowance", "refund_paid", "payment_status"
    ).iterator(chunk_size=500)
    return summarize(order, others, duplicate_profiles=duplicate, opening=opening_due(order.customer_id))
