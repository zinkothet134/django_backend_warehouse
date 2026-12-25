"""Atomic allocation of excess checkout receipts to verified old sales.
Uses the existing sale payment ledger and separate pre-POS opening ledger.
"""
from decimal import Decimal
from django.db.models import Q, Sum
from rest_framework.exceptions import PermissionDenied, ValidationError
from .models import Customer, Order, OrderPayment, OrderActionAudit, OpeningBalanceEntry
from .opening_balance import opening_due, append_locked
from .opening_math import split_excess
from django.utils import timezone

ZERO = Decimal('0.00')


def allocation_plan(excess, orders):
    """Oldest first. Refuse excess beyond verified eligible debts."""
    if excess <= ZERO:
        raise ValueError('Positive excess required.')
    remaining = excess
    plan = []
    for old in orders:
        due = old.balance_due
        if due is None or due <= ZERO:
            continue
        take = min(due, remaining)
        plan.append((old, take))
        remaining -= take
        if remaining == ZERO:
            return plan
    raise ValueError('Extra payment exceeds the verified outstanding balance. Reduce the amount or return the excess as change.')


def lock_debt_account(customer, request, reference):
    # Same permission as the existing follow-up payment API.
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated or not user.is_active or not (
        user.is_superuser or getattr(user, 'role', None) in ('ADMIN', 'CASHIER', 'SALES')
    ) or not user.has_perm('sales.add_orderpayment'):
        raise PermissionDenied('You need the customer payment collection permission to settle earlier debts.')
    if customer is None or reference is None:
        raise ValidationError({'amount_paid': 'Select an existing customer account and provide a checkout reference.'})
    # PostgreSQL tenant schema; NO KEY UPDATE permits concurrent foreign-key checks.
    customer = Customer.objects.select_for_update(no_key=True).get(pk=customer.pk)
    if OrderPayment.objects.filter(client_reference=reference).exists() or OpeningBalanceEntry.objects.filter(reference=reference).exists():
        raise ValidationError({'amount_paid': 'This checkout reference has already been used. Check Order History; do not submit the sale again.'})
    contacts = Q()
    phone = (customer.phone or '').strip()
    email = (customer.email or '').strip()
    if phone:
        contacts |= Q(phone=phone)
    if email and email.lower() != 'default@gmail.com':
        contacts |= Q(email__iexact=email)
    if contacts and Customer.objects.filter(contacts).exclude(pk=customer.pk).exists():
        raise ValidationError({'customer': 'Duplicate customer contact detected. Reconcile customer accounts before paying old debts.'})
    # Other collection/return endpoints lock the same order rows. Legacy unverified
    # orders are never automatically paid, and the live balance remains qualified.
    old_orders = list(Order.objects.select_for_update().filter(
        customer_id=customer.pk, status='COMPLETED',
        payment_status__in=['UNPAID', 'PARTIAL'],
    ).order_by('created_at', 'pk'))
    return customer, old_orders


def validated_plan(excess, orders, opening_customer=None):
    try:
        opening_paid, remaining = split_excess(excess, opening_due(opening_customer.pk) if opening_customer else ZERO)
        plan = ([(None, opening_paid)] if opening_paid else []) + (allocation_plan(remaining, orders) if remaining else [])
    except ValueError as exc:
        raise ValidationError({'amount_paid': str(exc)}) from exc
    for old, _ in plan:
        if old is None:
            continue
        ledger = OrderPayment.objects.filter(order=old).aggregate(n=Sum('amount'))['n'] or ZERO
        if ledger != old.amount_paid:
            raise ValidationError({'amount_paid': f'Order #{old.pk} payment history needs reconciliation before collection.'})
    return plan


def settle_old_debts(order, plan, reference, actor, notes):
    """Must be called inside the enclosing checkout transaction, with locked rows."""
    if not plan:
        return
    allocations = []
    total = ZERO
    opening_paid = ZERO
    for idx, (old, amount) in enumerate(plan):
        if old is None:
            append_locked(order.customer, action="PAYMENT", amount=amount,
                expected_due=opening_due(order.customer_id), as_of=timezone.localdate(),
                notes=f"Opening balance paid at checkout #{order.pk}" + (f" — {notes}" if notes else ""),
                actor=actor, reference=reference, payment_method=order.payment_method, checkout_order=order)
            opening_paid += amount
            total += amount
            continue
        before = old.balance_due
        payment = OrderPayment.objects.create(
            order=old, amount=amount, payment_method=order.payment_method,
            notes=f'Previous debt paid at checkout #{order.pk}' + (f' — {notes}' if notes else ''),
            received_by=actor, source='FOLLOWUP',
            client_reference=reference if idx == 0 else None,
        )
        old.amount_paid += amount
        after = old.balance_due
        old.payment_status = 'PAID' if after == ZERO else 'PARTIAL'
        if after == ZERO:
            old.payment_due_date = None
        old.save(update_fields=['amount_paid', 'payment_status', 'payment_due_date'])
        row = {'order_id': old.pk, 'payment_id': payment.pk, 'amount': str(amount),
               'before': str(before), 'after': str(after)}
        allocations.append(row)
        total += amount
        OrderActionAudit.objects.create(order=old, action='DEBT_IN', actor=actor,
            reason='Debt payment received with another sale', details={**row, 'checkout_order_id': order.pk})
    OrderActionAudit.objects.create(order=order, action='DEBT_PAY', actor=actor,
        reason='Excess checkout payment allocated to previous debts', details={
            'reference': str(reference), 'sale_paid': str(order.amount_paid),
            'old_debt_paid': str(total), 'opening_balance_paid': str(opening_paid), 'received': str(order.amount_paid + total),
            'allocations': allocations,
        })


def receipt_debt_payment(order):
    """Historical split, not the changing live account balance."""
    entry = order.action_audit.filter(action='DEBT_PAY').order_by('id').first()
    return entry.details if entry else None
