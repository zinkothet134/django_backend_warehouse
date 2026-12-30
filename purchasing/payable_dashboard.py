"""Tenant-private, read-only supplier payable dashboard.

Current balances use the existing verified PO and paper ledgers; the date
range applies only to actual payments, never to today's outstanding balances.
"""
from datetime import timedelta

from django.db import connection, transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from customers.branding import current_branding
from .models import Supplier, SupplierPayment, SupplierOpeningBalanceEntry, ZERO
from .opening_balance import with_opening_balances, METHODS
from .statement import require_admin, amount, day, TZ

BUCKETS = ("overdue", "due_today", "upcoming", "undated_po")
BALANCE_KEYS = ("opening_due", "po_due", "total_due", *BUCKETS, "undated_total")
AMOUNT_KEYS = (*BALANCE_KEYS, "period_po_paid", "period_opening_paid", "period_paid")
COUNT_KEYS = ("unverified_po_count", "open_po_count", "overdue_po_count")
PAYMENT_METHODS = (*METHODS, "UNKNOWN")


class DashboardDates(serializers.Serializer):
    start = serializers.DateField(required=False)
    end = serializers.DateField(required=False)

    def validate(self, data):
        today = timezone.localdate(timezone=TZ)
        end = data.get("end", today)
        start = data.get("start", end.replace(day=1))
        if start > end or end > today or end - start > timedelta(days=365):
            raise ValidationError("Choose a valid payment date range, up to 366 days ending today or earlier.")
        return {"start": start, "end": end, "today": today}


def empty_money():
    return dict.fromkeys(AMOUNT_KEYS, ZERO)


def money_strings(row, keys):
    return {**row, **{k: amount(row[k]) for k in keys}}


def payment_bucket(due_date, today):
    if due_date is None:
        return "undated_po"
    if due_date < today:
        return "overdue"
    if due_date == today:
        return "due_today"
    return "upcoming"


def method_key(value):
    return value if value in METHODS else "UNKNOWN"


def collect_dashboard(start, end, today):
    # The exact same prefetch + balance_due rules as the supplier list.
    suppliers = list(with_opening_balances(Supplier.objects.all()).order_by("name", "pk"))
    rows = {}
    open_orders = []
    by_method = {method: {"method": method, "po_paid": ZERO, "opening_paid": ZERO, "total_paid": ZERO}
                 for method in PAYMENT_METHODS}
    method_by_supplier = {}

    for supplier in suppliers:
        row = {"id": supplier.pk, "name": supplier.name, **empty_money(), **dict.fromkeys(COUNT_KEYS, 0)}
        row["opening_due"] = supplier.opening_balance_due
        for po in supplier._payable_orders:
            if not po.payment_tracking_verified:
                row["unverified_po_count"] += 1
                continue
            due = po.balance_due
            if due <= ZERO:
                continue
            bucket = payment_bucket(po.payment_due_date, today)
            row["po_due"] += due
            row[bucket] += due
            row["open_po_count"] += 1
            if bucket == "overdue":
                row["overdue_po_count"] += 1
            open_orders.append({
                "id": po.pk, "supplier_id": supplier.pk, "supplier_name": supplier.name,
                "order_date": day(po.order_date).isoformat(), "payment_due_date": po.payment_due_date.isoformat() if po.payment_due_date else None,
                "status": po.status, "bucket": bucket,
                "days_overdue": (today - po.payment_due_date).days if bucket == "overdue" else 0,
                "total": amount(po.total_amount), "paid": amount(po.amount_paid),
                "allowance": amount(po.return_allowance), "refund": amount(po.refund_received),
                "due": amount(due),
            })
        row["total_due"] = row["opening_due"] + row["po_due"]
        row["undated_total"] = row["opening_due"] + row["undated_po"]
        rows[supplier.pk] = row

    def add_payment(supplier_id, method, field, value):
        # These are ledger allocations, never the batch metadata. A transfer
        # split among POs and paper balance is summed exactly once.
        method = method_key(method)
        kind = "period_po_paid" if field == "po_paid" else "period_opening_paid"
        rows[supplier_id][kind] += value
        rows[supplier_id]["period_paid"] += value
        by_method[method][field] += value
        by_method[method]["total_paid"] += value
        detail = method_by_supplier.setdefault((supplier_id, method), {
            "supplier_id": supplier_id, "supplier_name": rows[supplier_id]["name"], "method": method,
            "po_paid": ZERO, "opening_paid": ZERO, "total_paid": ZERO,
        })
        detail[field] += value
        detail["total_paid"] += value

    # Actual payments by their recorded payment dates, regardless of today's
    # PO status. Historical "verify opening" acknowledgments are not transfers.
    actual = SupplierPayment.objects.filter(is_opening_record=False, paid_on__range=(start, end))
    for record in actual.order_by().values("purchase_order__supplier_id", "method").annotate(total=Sum("amount")):
        add_payment(record["purchase_order__supplier_id"], record["method"], "po_paid", record["total"])
    paper = SupplierOpeningBalanceEntry.objects.filter(kind="PAYMENT", as_of__range=(start, end))
    for record in paper.order_by().values("supplier_id", "payment_method").annotate(total=Sum("delta")):
        add_payment(record["supplier_id"], record["payment_method"], "opening_paid", -record["total"])

    summary = {key: sum((r[key] for r in rows.values()), ZERO) for key in AMOUNT_KEYS}
    summary.update({key: sum(r[key] for r in rows.values()) for key in COUNT_KEYS})
    summary["supplier_count"] = len(rows)
    summary["outstanding_supplier_count"] = sum(r["total_due"] > ZERO for r in rows.values())
    summary["overdue_supplier_count"] = sum(r["overdue"] > ZERO for r in rows.values())
    legacy = SupplierPayment.objects.filter(is_opening_record=True, paid_on__range=(start, end)).aggregate(total=Sum("amount"))["total"] or ZERO
    summary["excluded_legacy_paid"] = amount(legacy)
    # Keep overdue oldest first, then due today, upcoming, undated.
    open_orders.sort(key=lambda r: (BUCKETS.index(r["bucket"]), r["payment_due_date"] or "", r["id"]))
    method_amounts = ("po_paid", "opening_paid", "total_paid")
    return {
        "business_name": current_branding()["name"],
        "as_of": today.isoformat(),
        "generated_at": timezone.localtime(timezone.now(), TZ).isoformat(),
        "start": start.isoformat(), "end": end.isoformat(),
        "currency": "MMK",
        "summary": money_strings(summary, AMOUNT_KEYS),
        "suppliers": [money_strings(row, AMOUNT_KEYS) for row in rows.values()],
        "open_orders": open_orders,
        "payment_methods": [money_strings(row, method_amounts) for row in by_method.values()],
        "supplier_payment_methods": [money_strings(row, method_amounts) for row in sorted(
            method_by_supplier.values(), key=lambda r: (r["supplier_name"], r["supplier_id"], PAYMENT_METHODS.index(r["method"])))],
    }


class SupplierPayableDashboard(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        require_admin(request)
        dates = DashboardDates(data=request.query_params)
        dates.is_valid(raise_exception=True)
        # Production uses PostgreSQL autocommit. The first statement in this
        # transaction fixes one read-only snapshot for all ledger queries so a
        # concurrent payment cannot appear only in half of the report.
        already_atomic = connection.in_atomic_block
        with transaction.atomic():
            if not already_atomic:
                with connection.cursor() as cursor:
                    cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            data = collect_dashboard(**dates.validated_data)
        response = Response(data)
        response["Cache-Control"] = "private, no-store"
        return response
