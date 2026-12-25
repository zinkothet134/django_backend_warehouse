"""Decimal-only rules shared by admin and checkout. No Django dependency."""
from decimal import Decimal, InvalidOperation

ZERO = Decimal("0.00")
MAX = Decimal("9999999999.99")


def money(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < ZERO or amount > MAX or amount != amount.quantize(Decimal(".01")):
            raise ValueError("Amount must be between 0 and 9,999,999,999.99, with at most two decimal places.")
        return amount.quantize(Decimal(".01"))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("Invalid amount (use a non-negative amount with up to two decimals).") from exc


def calculate(before, action, amount):
    before, amount = money(before), money(amount)
    if action == "SET":
        after = amount
    elif action == "PAYMENT":
        if amount <= ZERO or amount > before:
            raise ValueError("Payment must be positive and cannot exceed the opening balance.")
        after = before - amount
    else:
        raise ValueError("Unknown balance action.")
    if after == before:
        raise ValueError("No balance change to record.")
    return after - before, after


def split_excess(excess, opening_due):
    excess, opening_due = money(excess), money(opening_due)
    if excess <= ZERO:
        raise ValueError("Positive excess required.")
    opening_paid = min(excess, opening_due)
    return opening_paid, excess - opening_paid
