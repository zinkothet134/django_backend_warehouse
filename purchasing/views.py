"""Tenant-scoped purchasing endpoints.

POST payment and return operations are restricted to business admins. These
views use the current tenant schema provided by TenantMainMiddleware.
"""
from uuid import uuid4

from django.db import transaction
from django.db.models import F
from django.db.models import ProtectedError, Sum
from django.shortcuts import get_object_or_404
from rest_framework import filters, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from django_filters.rest_framework import DjangoFilterBackend

from .models import (
    Supplier, PurchaseOrder, SupplierPayment, SupplierReturnRequest,
    SupplierReturnDispatch, ZERO,
)
from inventory.models import Stock
from .pagination import SupplierPagination
from .opening_balance import with_opening_balances
from .serializers import (
    SupplierSerializer, PurchaseOrderSerializer, SupplierPaymentSerializer,
    SupplierReturnRequestSerializer, SupplierReturnDispatchSerializer,
    ConfirmSupplierReturnSerializer, OpeningPaymentSerializer,
    is_business_admin, purchase_action_lock,
)


def require_business_admin(user):
    if not is_business_admin(user):
        raise PermissionDenied("Only an active business Admin may perform this action.")


class SupplierViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated]
    queryset = Supplier.objects.all().order_by("-created_at")
    serializer_class = SupplierSerializer
    pagination_class = SupplierPagination

    def get_queryset(self):
        return with_opening_balances(super().get_queryset())

    filter_backends = [filters.SearchFilter]
    search_fields = ["name", "contact_name", "email"]

    def destroy(self, request, *args, **kwargs):
        require_business_admin(request.user)
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            return Response(
                {"detail": "Cannot delete a supplier with purchase or opening balance history."},
                status=status.HTTP_409_CONFLICT,
            )


class PurchaseOrderViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated]
    queryset = (
        PurchaseOrder.objects.select_related("supplier", "receipt_record")
        .prefetch_related("items__product_variant__product", "items__customer_return_dispatches", "payments", "claim_settlements", "return_requests__purchase_order_item", "return_requests__dispatch")
        .all().order_by("-order_date")
    )
    serializer_class = PurchaseOrderSerializer
    pagination_class = SupplierPagination
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ["status", "supplier", "payment_tracking_verified"]
    search_fields = ["id", "supplier__name"]

    def update(self, request, *args, **kwargs):
        require_business_admin(request.user)
        return super().update(request, *args, **kwargs)

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        require_business_admin(request.user)
        order = get_object_or_404(PurchaseOrder.objects.select_for_update(), pk=kwargs["pk"])
        reason = purchase_action_lock(order)
        if reason:
            return Response(
                {"detail": "Protected purchase order cannot be deleted. Receipt or financial reversal requires a dedicated workflow.", "action_lock_reason": reason},
                status=status.HTTP_409_CONFLICT,
            )
        try:
            order.delete()
        except ProtectedError:
            return Response({"detail": "Related records prevent deletion."}, status=status.HTTP_409_CONFLICT)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["get", "post"], url_path="payments")
    def payments(self, request, pk=None):
        if request.method == "GET":
            order = self.get_object()
            return Response(SupplierPaymentSerializer(order.payments.all(), many=True).data)

        require_business_admin(request.user)
        serializer = SupplierPaymentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payment_data = serializer.validated_data
        reference = payment_data["reference"]
        amount = payment_data["amount"]

        with transaction.atomic():
            order = get_object_or_404(PurchaseOrder.objects.select_for_update(), pk=pk)
            if not order.payment_tracking_verified:
                raise ValidationError({
                    "detail": "Verify this legacy order's opening payment history first."
                })
            if order.status == "CANCELLED":
                raise ValidationError({"detail": "Cannot pay a cancelled purchase order."})

            existing = SupplierPayment.objects.filter(
                purchase_order=order, reference=reference
            ).first()
            if existing:
                # Retry is safe only if all meaningful fields match.
                if (
                    existing.amount == amount
                    and existing.method == payment_data.get("method", "CASH")
                    and existing.paid_on == payment_data.get("paid_on", existing.paid_on)
                    and existing.notes == payment_data.get("notes", "")
                ):
                    return Response(SupplierPaymentSerializer(existing).data, status=200)
                return Response(
                    {"detail": "Payment reference already used for different payment data."},
                    status=status.HTTP_409_CONFLICT,
                )

            if order.balance_due is None or amount > order.balance_due:
                raise ValidationError({"amount": "Amount exceeds outstanding balance."})
            payment = SupplierPayment.objects.create(
                purchase_order=order,
                recorded_by=request.user,
                **payment_data,
            )
            return Response(SupplierPaymentSerializer(payment).data, status=201)

    @action(detail=True, methods=["post"], url_path="verify-opening")
    def verify_opening(self, request, pk=None):
        """Explicit reconciliation of pre-existing orders with unknown payment history."""
        require_business_admin(request.user)
        data = OpeningPaymentSerializer(data=request.data)
        data.is_valid(raise_exception=True)

        with transaction.atomic():
            order = get_object_or_404(PurchaseOrder.objects.select_for_update(), pk=pk)
            if order.payment_tracking_verified or order.payments.exists():
                raise ValidationError({"detail": "Payment history is already initialized."})
            previously_paid = data.validated_data["previously_paid"]
            if previously_paid > order.total_amount:
                raise ValidationError({
                    "previously_paid": "Cannot exceed purchase total."
                })
            if previously_paid > ZERO:
                SupplierPayment.objects.create(
                    purchase_order=order,
                    amount=previously_paid,
                    method="OTHER",
                    reference=f"OPENING-{uuid4().hex}",
                    notes=(data.validated_data.get("notes") or
                           "Verified pre-existing payment; not a new cash transfer"),
                    is_opening_record=True,
                    recorded_by=request.user,
                )
            order.payment_tracking_verified = True
            order.save(update_fields=["payment_tracking_verified"])
            return Response(PurchaseOrderSerializer(order).data)

    @action(detail=True, methods=["get", "post"], url_path="returns")
    def returns(self, request, pk=None):
        if request.method == "GET":
            order = self.get_object()
            return Response(
                SupplierReturnRequestSerializer(order.return_requests.all(), many=True).data
            )

        require_business_admin(request.user)
        data = SupplierReturnRequestSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        attrs = data.validated_data

        with transaction.atomic():
            order = get_object_or_404(PurchaseOrder.objects.select_for_update(), pk=pk)
            if order.status not in ("ORDERED", "RECEIVED"):
                raise ValidationError({"detail": "Return requests require ordered or received PO."})
            item = attrs["purchase_order_item"]
            if item.purchase_order_id != order.pk:
                raise ValidationError({"purchase_order_item": "Item belongs to another PO."})
            already_requested = (
                SupplierReturnRequest.objects.filter(
                    purchase_order_item=item, status__in=["REQUESTED", "RETURNED"]
                ).aggregate(total=Sum("quantity"))["total"] or 0
            )
            from sales.models import CustomerReturn
            already_requested += CustomerReturn.objects.filter(
                supplier_item=item, dispatched_at__isnull=False
            ).aggregate(total=Sum("quantity"))["total"] or 0
            if attrs["quantity"] + already_requested > item.quantity:
                raise ValidationError({
                    "quantity": "Requested returns exceed ordered quantity."
                })
            claim = SupplierReturnRequest.objects.create(
                purchase_order=order,
                requested_by=request.user,
                **attrs,
            )
            # Intentionally no stock subtraction / supplier-credit adjustment here.
            return Response(SupplierReturnRequestSerializer(claim).data, status=201)

    @action(
        detail=True, methods=["post"],
        url_path=r"returns/(?P<return_id>[0-9]+)/dispatch",
    )
    def dispatch_return(self, request, pk=None, return_id=None):
        """Mark goods physically dispatched and reduce selected stock once.

        Must be an active business ADMIN for this tenant. Never credits the
        supplier balance: those require separate, supplier-approved settlement.
        """
        require_business_admin(request.user)
        data = ConfirmSupplierReturnSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        location = data.validated_data["location"]

        with transaction.atomic():
            # Consistent lock order: parent PO, return request, stock row.
            order = get_object_or_404(
                PurchaseOrder.objects.select_for_update(), pk=pk
            )
            claim = get_object_or_404(
                SupplierReturnRequest.objects.select_for_update()
                .select_related("purchase_order_item__product_variant"),
                pk=return_id, purchase_order=order,
            )

            if claim.status == "RETURNED":
                previous = SupplierReturnDispatch.objects.select_related(
                    "stock__location"
                ).filter(return_request=claim).first()
                if previous and previous.stock.location_id == location.pk:
                    # Idempotent retry: do NOT subtract inventory again.
                    return Response(
                        SupplierReturnDispatchSerializer(previous).data,
                        status=status.HTTP_200_OK,
                    )
                return Response(
                    {"detail": "This return has already been dispatched."},
                    status=status.HTTP_409_CONFLICT,
                )

            if claim.status != "REQUESTED":
                raise ValidationError({"detail": "Return request is not active."})
            if order.status != "RECEIVED":
                raise ValidationError({
                    "detail": "Only received purchase orders may dispatch stock returns."
                })

            item = claim.purchase_order_item
            stock = Stock.objects.select_for_update().filter(
                variant_id=item.product_variant_id,
                location_id=location.pk,
            ).first()
            if stock is None:
                raise ValidationError({
                    "location": "No stock for this footwear variant at this location."
                })
            if stock.quantity_on_hand < claim.quantity:
                raise ValidationError({
                    "quantity": "Insufficient stock at the selected location."
                })

            # Conditional SQL update also protects against insufficient stock
            # if another stock-changing endpoint races with this operation.
            updated = Stock.objects.filter(
                pk=stock.pk, quantity_on_hand__gte=claim.quantity,
            ).update(quantity_on_hand=F("quantity_on_hand") - claim.quantity)
            if updated != 1:
                raise ValidationError({
                    "quantity": "Stock changed; recheck quantity and try again."
                })

            movement = SupplierReturnDispatch.objects.create(
                return_request=claim,
                stock=stock,
                quantity=claim.quantity,
                notes=data.validated_data.get("notes", ""),
                processed_by=request.user,
            )
            claim.status = "RETURNED"
            claim.save(update_fields=["status"])
            return Response(
                SupplierReturnDispatchSerializer(movement).data,
                status=status.HTTP_201_CREATED,
            )
