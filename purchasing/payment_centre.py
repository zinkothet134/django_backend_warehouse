"""An actual supplier payment, atomically allocated to existing payable ledgers."""
import json
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.parsers import JSONParser, MultiPartParser, FormParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from sales.opening_math import calculate
from .models import Supplier, PurchaseOrder, SupplierPayment, SupplierOpeningBalanceEntry, SupplierPaymentBatch, ZERO
from .opening_balance import opening_due, PAYABLE_STATUSES, METHODS
from .statement import require_admin, amount, day, clean_image, batch_proof, attach_batch_proof


class Conflict(APIException):
    status_code = 409
    default_detail = "Payable balance changed or reference already used. Reload and review before recording another payment."


class Allocation(serializers.Serializer):
    po_id = serializers.IntegerField(min_value=1)
    amount = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=Decimal("0.01"))
    expected_due = serializers.DecimalField(max_digits=20, decimal_places=2, min_value=ZERO)


class PaymentInput(serializers.Serializer):
    request_id = serializers.UUIDField()
    total_amount = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    method = serializers.ChoiceField(choices=METHODS)
    paid_on = serializers.DateField()
    external_reference = serializers.CharField(max_length=100, allow_blank=True, default="")
    notes = serializers.CharField(max_length=1000, allow_blank=True, default="")
    po_allocations = Allocation(many=True, max_length=500)
    opening_amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=ZERO)
    expected_opening_due = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=ZERO)

    def validate(self, data):
        rows = data["po_allocations"]
        if len({r["po_id"] for r in rows}) != len(rows):
            raise ValidationError("A PO can only be allocated once.")
        if data["total_amount"] != data["opening_amount"] + sum((r["amount"] for r in rows), ZERO):
            raise ValidationError("Total payment must exactly equal the allocated amounts.")
        if any(r["amount"] > r["expected_due"] for r in rows) or data["opening_amount"] > data["expected_opening_due"]:
            raise ValidationError("Allocation exceeds outstanding balance.")
        data["po_allocations"] = sorted(rows, key=lambda r: r["po_id"])
        return data


def fingerprint(supplier_id, data):
    return sha256(json.dumps([supplier_id, data], default=str, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def batch_data(batch):
    return {
        "id": batch.pk, "request_id": str(batch.request_id), "total_amount": amount(batch.total_amount),
        "method": batch.method, "paid_on": batch.paid_on.isoformat(), "external_reference": batch.external_reference,
        "notes": batch.notes, "recorded_by": batch.recorded_by, "created_at": batch.created_at.isoformat(),
        "proof_available": bool(batch.image_digest),
        "po_allocations": [{"po_id": p.purchase_order_id, "amount": amount(p.amount)} for p in batch.po_payments.all()],
        "opening_amount": amount(sum((-e.delta for e in batch.opening_payments.all()), ZERO)),
    }


def private(data, status=200):
    response = Response(data, status=status)
    response["Cache-Control"] = "private, no-store"
    return response


class SupplierPaymentCentre(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get(self, request, supplier_id):
        require_admin(request)
        supplier = get_object_or_404(Supplier, pk=supplier_id)
        orders = PurchaseOrder.objects.filter(supplier=supplier, status__in=PAYABLE_STATUSES).prefetch_related(
            "items__product_variant__product", "payments", "claim_settlements").order_by("order_date", "pk")
        rows, unknown = [], 0
        for po in orders:
            if not po.payment_tracking_verified:
                unknown += 1
                continue
            if po.balance_due <= ZERO:
                continue
            rows.append({"id": po.pk, "date": day(po.order_date).isoformat(), "status": po.status,
                         "due": amount(po.balance_due), "total": amount(po.total_amount),
                         "products": [{"name": i.product_variant.product.name, "sku": i.product_variant.sku}
                                      for i in po.items.all()]})
        try:
            page = int(request.query_params.get("history_page", "1"))
            if not 1 <= page <= 100000:
                raise ValueError()
        except ValueError:
            raise ValidationError("Invalid history page.")
        history = SupplierPaymentBatch.objects.filter(supplier=supplier).defer("image_jpeg").prefetch_related("po_payments", "opening_payments")
        start = (page - 1) * 20
        batches = list(history[start:start+21])
        return private({"supplier_id": supplier.pk, "today": timezone.localdate().isoformat(),
                        "opening_due": amount(opening_due(supplier.pk)), "orders": rows, "unverified_count": unknown,
                        "history": [batch_data(b) for b in batches[:20]], "history_page": page, "has_next": len(batches) > 20})

    def post(self, request, supplier_id):
        require_admin(request)
        # Multipart puts the typed JSON payload in a single field. Evidence is optional.
        raw = request.data
        if "payload" in raw:
            try:
                raw = json.loads(raw["payload"])
            except (TypeError, ValueError):
                raise ValidationError("Invalid payment payload.")
        serializer = PaymentInput(data=raw)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        image = clean_image(request.FILES["image"]) if "image" in request.FILES else None
        digest = fingerprint(supplier_id, data)
        try:
            with transaction.atomic():
                # Same supplier lock as Django Admin opening balance. Lock POs in PK order,
                # using the existing PO-payment lock. All financial writes commit together.
                supplier = get_object_or_404(Supplier.objects.select_for_update(no_key=True), pk=supplier_id)
                prior = SupplierPaymentBatch.objects.select_for_update().filter(request_id=data["request_id"]).first()
                if prior:
                    if prior.supplier_id != supplier.pk or prior.payload_digest != digest:
                        raise Conflict("Payment request already used for different details.")
                    if image is not None:
                        attach_batch_proof(prior, image, request.user)
                    return private(batch_data(prior))
                if data["paid_on"] > timezone.localdate():
                    raise ValidationError("Payment date cannot be in the future.")
                if data["opening_amount"] and data["paid_on"] != timezone.localdate():
                    raise ValidationError("Opening balance payments must use today's date.")
                rows = data["po_allocations"]
                orders = {po.pk: po for po in PurchaseOrder.objects.select_for_update().filter(
                    supplier=supplier, pk__in=[r["po_id"] for r in rows]).order_by("pk")}
                if len(orders) != len(rows):
                    raise ValidationError("Selection contains an invalid PO.")
                for r in rows:
                    po = orders[r["po_id"]]
                    if po.status not in PAYABLE_STATUSES or not po.payment_tracking_verified:
                        raise ValidationError("Only verified, ordered or received POs can be paid.")
                    if po.balance_due != r["expected_due"] or r["amount"] > po.balance_due:
                        raise Conflict("PO outstanding balance changed. Reload and review.")
                before = opening_due(supplier.pk)
                if data["opening_amount"]:
                    if before != data["expected_opening_due"]:
                        raise Conflict("Opening balance changed. Reload and review.")
                    try:
                        delta, after = calculate(before, "PAYMENT", data["opening_amount"])
                    except ValueError as exc:
                        raise ValidationError(str(exc)) from exc
                if data["external_reference"] and SupplierPaymentBatch.objects.filter(
                        supplier=supplier, method=data["method"], external_reference=data["external_reference"]).exists():
                    raise Conflict("This transfer reference has already been recorded for this supplier and method.")
                batch = SupplierPaymentBatch.objects.create(supplier=supplier, request_id=data["request_id"],
                    payload_digest=digest, total_amount=data["total_amount"], method=data["method"], paid_on=data["paid_on"],
                    external_reference=data["external_reference"], notes=data["notes"], recorded_by=str(request.user)[:255])
                for r in rows:
                    SupplierPayment.objects.create(purchase_order=orders[r["po_id"]], batch=batch, amount=r["amount"],
                        method=batch.method, paid_on=batch.paid_on, reference=f"payment-centre:{batch.request_id}",
                        notes=batch.notes, recorded_by=request.user)
                if data["opening_amount"]:
                    SupplierOpeningBalanceEntry.objects.create(supplier=supplier, batch=batch, kind="PAYMENT",
                        before=before, delta=delta, after=after, as_of=batch.paid_on,
                        notes=f"Payment centre #{batch.pk}. {batch.notes}".strip(),
                        actor=str(request.user)[:255], reference=uuid4(), payment_method=batch.method)
                if image is not None:
                    attach_batch_proof(batch, image, request.user)
                return private(batch_data(batch), status=201)
        except IntegrityError as exc:
            # Atomic block rolled back. Never return partial allocations.
            raise Conflict() from exc


class SupplierBatchProof(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def get(self, request, supplier_id, batch_id):
        require_admin(request)
        batch = get_object_or_404(SupplierPaymentBatch, pk=batch_id, supplier_id=supplier_id)
        return batch_proof(batch)

    @transaction.atomic
    def post(self, request, supplier_id, batch_id):
        require_admin(request)
        image = clean_image(request.FILES.get("image"))
        batch = get_object_or_404(SupplierPaymentBatch.objects.select_for_update(), pk=batch_id, supplier_id=supplier_id)
        created = attach_batch_proof(batch, image, request.user)
        return private({"proof_available": True}, status=201 if created else 200)
