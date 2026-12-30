"""Read-only supplier reconciliation and separately stored, private proof images."""
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from zoneinfo import ZoneInfo

from django.db import connection, transaction
from django.db.models import Q
from django.http import HttpResponse, Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django_tenants.utils import get_public_schema_name
from PIL import Image, ImageOps, UnidentifiedImageError
from rest_framework import serializers
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from customers.branding import current_branding
from .models import (
    Supplier, PurchaseOrder, SupplierPayment, SupplierOpeningBalanceEntry,
    SupplierPaymentProof, SupplierPaymentBatch, ZERO,
)
from .opening_balance import PAYABLE_STATUSES
from .serializers import is_business_admin

TZ = ZoneInfo("Asia/Yangon")
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 12_000_000
MAX_PERIOD_ROWS = 2000


def day(value):
    return timezone.localtime(value, TZ).date()


def amount(value):
    return format(value, ".2f")


def require_admin(request):
    if (getattr(connection, "schema_name", None) in (None, get_public_schema_name())
            or not is_business_admin(request.user)):
        raise PermissionDenied("Active tenant business administrator required.")


class StatementDates(serializers.Serializer):
    start = serializers.DateField(required=False)
    end = serializers.DateField(required=False)

    def validate(self, data):
        today = timezone.localdate(timezone=TZ)
        end = data.get("end", today)
        start = data.get("start", end - timedelta(days=13))
        if start > end or end > today or (end - start).days > 365:
            raise ValidationError("Choose a valid date range, up to 366 days ending today or earlier.")
        return {"start": start, "end": end}


def build_statement(supplier_id, start=None, end=None, *, selected_ids=None, include_opening=False):
    """Use one set of in-memory ledger rows for all amounts and details.

    PO order dates and current payable statuses are all the historical PO data
    available: this is a dated reconciliation of records, not a historical
    snapshot of status changes/invoices. Current payable is computed exactly
    as the existing supplier balance, per verified PO with clamping.
    """
    supplier = get_object_or_404(Supplier, pk=supplier_id)
    selected = selected_ids is not None
    orders_qs = PurchaseOrder.objects.filter(supplier=supplier)
    if selected:
        orders_qs = orders_qs.filter(pk__in=selected_ids)
    orders = list(orders_qs.prefetch_related("items__product_variant__product", "payments", "claim_settlements")
        .order_by("order_date", "pk"))
    if selected and (not orders or len(orders) != len(selected_ids) or
                     any(po.status not in PAYABLE_STATUSES or not po.payment_tracking_verified for po in orders)):
        raise ValidationError({"po_ids": "Selection contains missing, ineligible or unverified POs. Reload and select again."})
    paper_included = not selected or include_opening
    entries = (list(SupplierOpeningBalanceEntry.objects.filter(supplier=supplier).order_by("as_of", "pk"))
               if paper_included else [])
    proof_filter = Q(payment__purchase_order__in=orders_qs)
    if paper_included:
        proof_filter |= Q(opening_payment__supplier_id=supplier_id)
    proof_pairs = SupplierPaymentProof.objects.filter(proof_filter).values_list("payment_id", "opening_payment_id")
    proofs = {("po", p) if p is not None else ("opening", o) for p, o in proof_pairs}
    batch_details = {pk: (ref or f"Transfer #{pk}", bool(digest)) for pk, ref, digest in
        SupplierPaymentBatch.objects.filter(supplier=supplier).values_list("pk", "external_reference", "image_digest")}
    batch_proofs = {pk for pk, item in batch_details.items() if item[1]}
    events, details, unverified, excluded_payments = [], [], [], []
    current_po = ZERO
    current_opening = sum((e.delta for e in entries), ZERO)

    def event(kind, date, delta, **fields):
        events.append(dict(kind=kind, date=date, delta=delta, **fields))

    for entry in entries:
        if entry.kind == "PAYMENT":
            event("OPENING_PAYMENT", entry.as_of, entry.delta, payment_id=entry.pk,
                  proof_kind="opening", proof_available=(("opening", entry.pk) in proofs or entry.batch_id in batch_proofs),
                  method=entry.payment_method, reference=batch_details.get(entry.batch_id, (str(entry.reference), False))[0])
        else:
            event("PAPER_ADJUSTMENT", entry.as_of, entry.delta,
                  reference=f"Opening #{entry.pk}")

    for po in orders:
        dated = day(po.order_date)
        if po.status not in PAYABLE_STATUSES:
            if po.payments.exists():
                excluded_payments.append({"id": po.pk, "status": po.status})
            continue
        if not po.payment_tracking_verified:
            unverified.append({"id": po.pk, "date": dated.isoformat(), "status": po.status,
                               "total": amount(po.total_amount)})
            continue
        current_po += po.balance_due
        event("PURCHASE", dated, po.total_amount, po_id=po.pk)
        for payment in po.payments.all():
            if payment.is_opening_record:
                event("LEGACY_PO_PAYMENT", payment.paid_on, -payment.amount,
                      po_id=po.pk, reference=f"Opening PO #{payment.pk}")
            else:
                event("PO_PAYMENT", payment.paid_on, -payment.amount, po_id=po.pk,
                      payment_id=payment.pk, proof_kind="po", method=payment.method,
                      reference=batch_details.get(payment.batch_id, (payment.reference, False))[0], proof_available=(("po", payment.pk) in proofs or payment.batch_id in batch_proofs))
        for claim in po.claim_settlements.all():
            event("RETURN_ALLOWANCE", day(claim.created_at), -claim.allowance,
                  po_id=po.pk, reference=f"Return #{claim.pk}")
            if claim.refund:
                event("SUPPLIER_REFUND", day(claim.created_at), claim.refund,
                      po_id=po.pk, method=claim.refund_method, reference=f"Refund #{claim.pk}")
        # Include all period POs, older unpaid POs, and older POs with activity
        # in the chosen period. Mark balances as current, not period closing.
        has_period_activity = (selected or start <= dated <= end or
            any(start <= p.paid_on <= end for p in po.payments.all()) or
            any(start <= day(c.created_at) <= end for c in po.claim_settlements.all()))
        if has_period_activity or po.balance_due > ZERO:
            details.append({
                "id": po.pk, "date": dated.isoformat(), "status": po.status,
                "total": amount(po.total_amount), "paid": amount(po.amount_paid),
                "allowance": amount(po.return_allowance), "refund": amount(po.refund_received),
                "current_due": amount(po.balance_due),
                "items": [{"sku": i.product_variant.sku,
                           "name": i.product_variant.product.name, "quantity": i.quantity,
                           "unit_cost": amount(i.unit_cost), "line_total": amount(i.line_total)}
                          for i in po.items.all()],
            })

    # A selection is a lifetime reconciliation of exactly those POs, not
    # a date-filtered slice of their payments. No other supplier debt leaks in.
    if selected:
        start = min(e["date"] for e in events)
        end = max(e["date"] for e in events)
    opening = sum((e["delta"] for e in events if e["date"] < start), ZERO)
    movement = [e for e in events if start <= e["date"] <= end]
    movement.sort(key=lambda e: (e["date"], e.get("po_id", 0), e["kind"], e.get("payment_id", 0)))
    def subtotal(*kinds):
        return sum((e["delta"] for e in movement if e["kind"] in kinds), ZERO)
    closing = opening + sum((e["delta"] for e in movement), ZERO)
    current = current_opening + current_po
    future = sum(1 for e in events if e["date"] > timezone.localdate(timezone=TZ))
    mismatch = sum((e["delta"] for e in events), ZERO) != current
    if len(movement) + sum(len(po["items"]) + 1 for po in details) + len(unverified) + len(excluded_payments) > MAX_PERIOD_ROWS:
        raise ValidationError("Statement is too large. Select fewer POs or a shorter period.")
    return {
        "supplier": {"id": supplier.pk, "name": supplier.name},
        "business_name": current_branding()["name"],
        "generated_at": timezone.localtime(timezone.now(), TZ).isoformat(),
        "start": start.isoformat(), "end": end.isoformat(),
        "scope": "selected" if selected else "period",
        "selected_po_ids": sorted(selected_ids) if selected else [],
        "includes_paper_balance": paper_included,
        "summary": {
            "opening": amount(opening), "purchases": amount(subtotal("PURCHASE")),
            "payments": amount(-subtotal("PO_PAYMENT", "OPENING_PAYMENT")),
            "po_payments": amount(-subtotal("PO_PAYMENT")),
            "paper_payments": amount(-subtotal("OPENING_PAYMENT")),
            "legacy_paid": amount(-subtotal("LEGACY_PO_PAYMENT")),
            "paper_adjustments": amount(subtotal("PAPER_ADJUSTMENT")),
            "allowances": amount(-subtotal("RETURN_ALLOWANCE")),
            "refunds": amount(subtotal("SUPPLIER_REFUND")),
            "closing": amount(closing), "current_due": amount(current),
            "current_po_due": amount(current_po), "current_opening_due": amount(current_opening),
        },
        "events": [{**e, "date": e["date"].isoformat(), "delta": amount(e["delta"])} for e in movement],
        "orders": details, "unverified": unverified, "excluded_payments": excluded_payments,
        "future_event_count": future, "balance_mismatch": mismatch,
    }


class SupplierStatement(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, supplier_id):
        require_admin(request)
        dates = StatementDates(data=request.query_params)
        dates.is_valid(raise_exception=True)
        result = build_statement(supplier_id, **dates.validated_data)
        response = Response(result)
        response["Cache-Control"] = "private, no-store"
        return response



class SelectedPOs(serializers.Serializer):
    po_ids = serializers.ListField(child=serializers.IntegerField(min_value=1, max_value=9223372036854775807),
                                   allow_empty=False, max_length=MAX_PERIOD_ROWS)
    include_opening = serializers.BooleanField(default=False)

    def validate_po_ids(self, values):
        if len(set(values)) != len(values):
            raise ValidationError("Duplicate POs are not allowed.")
        return values


class SupplierStatementChoices(APIView):
    """All supplier PO candidates, including old paid and unverified records."""
    permission_classes = [IsAuthenticated]

    def get(self, request, supplier_id):
        require_admin(request)
        supplier = get_object_or_404(Supplier, pk=supplier_id)
        orders = PurchaseOrder.objects.filter(supplier=supplier).prefetch_related(
            "items__product_variant__product", "payments", "claim_settlements").order_by("-order_date", "-pk")
        choices = []
        for po in orders:
            selectable = po.status in PAYABLE_STATUSES and po.payment_tracking_verified
            choices.append({
                "id": po.pk, "date": day(po.order_date).isoformat(), "status": po.status,
                "verified": po.payment_tracking_verified, "selectable": selectable,
                "total": amount(po.total_amount),
                "current_due": amount(po.balance_due) if selectable else None,
                "products": list(dict.fromkeys(
                    i.product_variant.product.name + " · " + i.product_variant.sku for i in po.items.all()
                )),
            })
        response = Response({"supplier_id": supplier_id, "orders": choices})
        response["Cache-Control"] = "private, no-store"
        return response


class SupplierSelectedStatement(APIView):
    """Read-only POST permits large selections without query-string truncation."""
    permission_classes = [IsAuthenticated]

    def post(self, request, supplier_id):
        require_admin(request)
        serializer = SelectedPOs(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = build_statement(supplier_id,
                                 selected_ids=serializer.validated_data["po_ids"],
                                 include_opening=serializer.validated_data["include_opening"])
        response = Response(result)
        response["Cache-Control"] = "private, no-store"
        return response


def clean_image(upload):
    if upload is None or upload.size <= 0 or upload.size > MAX_IMAGE_BYTES:
        raise ValidationError({"image": "Choose a JPEG, PNG or WebP image up to 5 MB."})
    raw = upload.read(MAX_IMAGE_BYTES + 1)
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValidationError({"image": "Image exceeds 5 MB."})
    try:
        with Image.open(BytesIO(raw)) as src:
            if src.format not in ("JPEG", "PNG", "WEBP") or src.width * src.height > MAX_PIXELS or getattr(src, "n_frames", 1) != 1:
                raise ValueError("Unsupported or oversized image.")
            image = ImageOps.exif_transpose(src).convert("RGBA")
            image.thumbnail((2200, 2200), Image.Resampling.LANCZOS)
            flattened = Image.new("RGB", image.size, "white")
            flattened.paste(image, mask=image.getchannel("A"))
            out = BytesIO()
            flattened.save(out, "JPEG", quality=87, optimize=True)
            return out.getvalue()
    except (OSError, ValueError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombError):
        raise ValidationError({"image": "Invalid or oversized image. Use a normal JPEG, PNG or WebP screenshot."})


class ProofConflict(APIException):
    status_code = 409
    default_detail = "A different proof already exists. It has not been overwritten."


def attach_batch_proof(batch, image, user):
    """Caller holds the batch row lock (or has just inserted it)."""
    digest = sha256(image).hexdigest()
    if batch.image_digest:
        if batch.image_digest != digest:
            raise ProofConflict()
        return False
    batch.image_jpeg = image
    batch.image_digest = digest
    batch.proof_recorded_by = str(user)[:255]
    batch.proof_recorded_at = timezone.now()
    batch.save(update_fields=["image_jpeg", "image_digest", "proof_recorded_by", "proof_recorded_at"])
    return True


def batch_proof(batch):
    if not batch.image_jpeg:
        raise Http404("Payment proof not attached.")
    response = HttpResponse(bytes(batch.image_jpeg), content_type="image/jpeg")
    response["Content-Disposition"] = f'attachment; filename="supplier-transfer-{batch.pk}.jpg"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


class SupplierProof(APIView):
    """One immutable proof per actual payment; authenticated blob only."""
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def target(self, supplier_id, kind, payment_id, lock=False):
        if kind == "po":
            qs = SupplierPayment.objects.filter(purchase_order__supplier_id=supplier_id, is_opening_record=False)
            obj = get_object_or_404(qs.select_for_update() if lock else qs, pk=payment_id)
            return {"payment": obj}
        if kind == "opening":
            qs = SupplierOpeningBalanceEntry.objects.filter(supplier_id=supplier_id, kind="PAYMENT")
            obj = get_object_or_404(qs.select_for_update() if lock else qs, pk=payment_id)
            return {"opening_payment": obj}
        raise ValidationError("Unknown payment kind.")

    def get(self, request, supplier_id, kind, payment_id):
        require_admin(request)
        target = self.target(supplier_id, kind, payment_id)
        entry = next(iter(target.values()))
        if entry.batch_id:
            return batch_proof(get_object_or_404(SupplierPaymentBatch, pk=entry.batch_id, supplier_id=supplier_id))
        proof = get_object_or_404(SupplierPaymentProof, **target)
        response = HttpResponse(bytes(proof.image_jpeg), content_type="image/jpeg")
        response["Content-Disposition"] = f'attachment; filename="supplier-payment-{kind}-{payment_id}.jpg"'
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    @transaction.atomic
    def post(self, request, supplier_id, kind, payment_id):
        require_admin(request)
        target = self.target(supplier_id, kind, payment_id, lock=True)
        image = clean_image(request.FILES.get("image"))
        entry = next(iter(target.values()))
        if entry.batch_id:
            batch = get_object_or_404(SupplierPaymentBatch.objects.select_for_update(), pk=entry.batch_id, supplier_id=supplier_id)
            created = attach_batch_proof(batch, image, request.user)
            response = Response({"proof_available": True}, status=201 if created else 200)
            response["Cache-Control"] = "private, no-store"
            return response
        digest = sha256(image).hexdigest()
        proof, created = SupplierPaymentProof.objects.get_or_create(**target, defaults={
            "image_jpeg": image, "digest": digest, "recorded_by": str(request.user)[:255]})
        if not created and proof.digest != digest:
            return Response({"detail": "A different proof already exists. It has not been overwritten."}, status=409)
        response = Response({"proof_available": True}, status=201 if created else 200)
        response["Cache-Control"] = "private, no-store"
        return response
