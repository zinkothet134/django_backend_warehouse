import hashlib
import uuid
from django.db import transaction, connection
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django_tenants.utils import get_public_schema_name
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied, ValidationError
from .models import Order, ReceiptPrinter, ReceiptPrintJob
from .customer_balance import customer_balance
from .debt_checkout import receipt_debt_payment


def tenant_only():
    if connection.schema_name == get_public_schema_name():
        raise PermissionDenied("Tenant required.")


def allowed_staff(request):
    tenant_only()
    if not (request.user.is_superuser or request.user.role in ("ADMIN", "CASHIER", "SALES")):
        raise PermissionDenied("Receipt printing is restricted to sales staff.")


def receipt_balance_option(request):
    value = request.data.get("include_customer_balance", False)
    if type(value) is not bool:
        raise ValidationError("include_customer_balance must be a JSON boolean.")
    return value


from customers.branding import current_branding


def snapshot(order, *, include_customer_balance=True):
    customer = order.customer if order.customer_id else None
    return {
        "business": current_branding(),
        "customer_phone": (customer.phone or "") if customer else "",
        "customer_address": (customer.address or "") if customer else "",
        "include_customer_balance": include_customer_balance,
        "id": order.pk, "created_at": order.created_at.isoformat(),
        "debt_payment": receipt_debt_payment(order),
        "account_balance": customer_balance(order) if include_customer_balance else None,
        "customer_name": order.customer_name or "Walk-in Customer", "cashier": order.cashier or "",
        "status": order.status, "payment_method": order.payment_method,
        "total_amount": str(order.total_amount), "delivery_fee": str(order.delivery_fee), "payment_status": order.payment_status,
        "return_allowance": str(order.return_allowance), "refund_paid": str(order.refund_paid),
        "adjusted_total": str(order.adjusted_total), "net_paid": str(order.net_paid),
        "amount_paid": None if order.payment_status == "UNVERIFIED" else str(order.amount_paid),
        "balance_due": None if order.balance_due is None else str(order.balance_due),
        "payment_due_date": str(order.payment_due_date) if order.payment_due_date else None,
        "items": [{"name": i.display_product_name if i.display_product_name is not None else "Unknown Product", "quantity": i.quantity,
                   "price": str(i.price_at_sale), "total": str(i.line_total)} for i in order.items.select_related("variant__product").all()],
    }


def job_status(job):
    return {"id": job.pk, "state": job.state, "detail": job.detail}


class QueueReceipt(APIView):
    permission_classes = [IsAuthenticated]
    @transaction.atomic
    def post(self, request, order_id):
        allowed_staff(request)
        try:
            request_id = uuid.UUID(str(request.data.get("request_id", "")))
        except ValueError:
            raise ValidationError("Valid request_id required.")
        language = request.data.get("language", "en")
        if language not in ("en", "my"):
            raise ValidationError("Unsupported receipt language.")
        order = get_object_or_404(Order.objects.select_for_update(), pk=order_id)
        if order.status != "COMPLETED":
            raise ValidationError("Only completed sales can be printed.")
        include_customer_balance = receipt_balance_option(request)
        printer = ReceiptPrinter.objects.filter(name="default", enabled=True).first()
        if not printer:
            return Response({"detail": "No print agent configured for this shop."}, status=503)
        job, created = ReceiptPrintJob.objects.get_or_create(request_id=request_id, defaults={"order": order, "document_kind": "SALE_ADJUSTED" if order.return_allowance else "SALE", "printer": printer, "payload": {**snapshot(order, include_customer_balance=include_customer_balance), "language": language}})
        if job.document_kind not in ("SALE", "SALE_ADJUSTED") or job.order_id != order.pk:
            raise ValidationError("Request ID belongs to a different order.")
        return Response(job_status(job), status=201 if created else 200)


class ReceiptBalance(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, order_id):
        allowed_staff(request)
        if not request.user.is_active:
            raise PermissionDenied("Active sales staff required.")
        order = get_object_or_404(Order, pk=order_id, status="COMPLETED")
        data = snapshot(order)
        fields = ("id", "delivery_fee", "debt_payment", "payment_status", "amount_paid", "balance_due", "return_allowance",
                  "refund_paid", "adjusted_total", "net_paid", "payment_due_date", "account_balance", "customer_phone", "customer_address")
        response = Response({key: data[key] for key in fields})
        response["Cache-Control"] = "no-store"
        return response


class ReceiptStatus(APIView):
    permission_classes = [IsAuthenticated]
    def get(self, request, job_id):
        allowed_staff(request)
        job = get_object_or_404(ReceiptPrintJob, pk=job_id)
        if job.document_kind not in ("SALE", "SALE_ADJUSTED") and not (request.user.is_active and (request.user.is_superuser or getattr(request.user, "role", None) == "ADMIN")):
            raise PermissionDenied("Business administrator required.")
        return Response(job_status(job))


class AgentBase(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    def printer(self, request):
        tenant_only()
        token = request.headers.get("X-Print-Token", "")
        if not token or len(token) > 128:
            raise AuthenticationFailed("Invalid print agent token.")
        printer = ReceiptPrinter.objects.filter(token_hash=hashlib.sha256(token.encode()).hexdigest(), enabled=True).first()
        if not printer:
            raise AuthenticationFailed("Invalid print agent token.")
        return printer


class ClaimReceipt(AgentBase):
    @transaction.atomic
    def post(self, request):
        printer = self.printer(request)
        jobs = ReceiptPrintJob.objects.select_for_update(skip_locked=True).filter(printer=printer, state="PENDING")
        # Old agents cannot interpret voucher payloads. Explicit capability opt-in.
        kinds = ["SALE"]
        if request.data.get("vouchers_v1") is True:
            kinds.append("VOUCHER_V1")
        if request.data.get("settlements_v1") is True:
            kinds.append("SALE_ADJUSTED")
        jobs = jobs.filter(document_kind__in=kinds)
        job = jobs.order_by("id").first()
        if job is None:
            return Response(status=204)
        job.state = "PROCESSING"
        job.claimed_at = timezone.now()
        job.save(update_fields=["state", "claimed_at"])
        return Response({"id": job.pk, "payload": job.payload})


class FinishReceipt(AgentBase):
    @transaction.atomic
    def post(self, request, job_id):
        printer = self.printer(request)
        job = get_object_or_404(ReceiptPrintJob.objects.select_for_update(), pk=job_id, printer=printer)
        state = request.data.get("state")
        if state not in ("SENT", "FAILED", "UNKNOWN"):
            raise ValidationError("Invalid terminal state.")
        if job.state == state:
            return Response(job_status(job))
        if job.state != "PROCESSING":
            return Response({"detail": "Job already finished."}, status=409)
        job.state = state
        job.detail = str(request.data.get("detail", ""))[:250]
        job.save(update_fields=["state", "detail"])
        return Response(job_status(job))
