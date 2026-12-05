# inventory/views.py
from rest_framework import viewsets
from django.db import transaction
from django.db.models import F, Case, When, Value, IntegerField
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework import status
from accounts.permissions import isWarehouseStaff
from .models import WarehouseLocation, Stock
from .serializers import WarehouseLocationSerializer, StockSerializer
from .pagination import InventoryPagination
from rest_framework import filters
from django_filters.rest_framework import DjangoFilterBackend

class DynamicInventoryViewSet(viewsets.ModelViewSet):
    def get_permissions(self):
        # Only warehouse staff can add, edit, or delete stock
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            permission_classes = [isWarehouseStaff]
        else:
            # Everyone logged in can view stock
            permission_classes = [IsAuthenticated]
        return [permission() for permission in permission_classes]
    
class WarehouseLocationViewSet(DynamicInventoryViewSet):
    queryset = WarehouseLocation.objects.all().order_by('name')
    serializer_class = WarehouseLocationSerializer
    

class StableStockOrderingFilter(filters.OrderingFilter):
    def get_ordering(self, request, queryset, view):
        ordering = list(super().get_ordering(request, queryset, view) or [])
        if not any(field.lstrip('-') == 'id' for field in ordering):
            ordering.append('id')
        return ordering


class StockViewSet(DynamicInventoryViewSet):
    # 'select_related' fixes the "N+1 Query Problem", making your database lookups lightning fast
    queryset = Stock.objects.select_related('variant__product', 'location').all().order_by('variant__product__name','-id')
    serializer_class = StockSerializer
    pagination_class = InventoryPagination

    # 1. Enable the search filter
    filter_backends = [filters.SearchFilter, DjangoFilterBackend, StableStockOrderingFilter]
    ordering_fields = ['variant__product__name', 'variant__sku', 'location__name',
                       'quantity_on_hand', 'last_updated', 'stock_status', 'id']
    ordering = ['variant__product__name', '-id']
    filterset_fields = ['variant', 'location']
    
    # 2. Map the relationships for the search bar
    search_fields = [
        'variant__sku',
        'variant__barcode',
        'variant__product__brand__name',
        'variant__product__category__name',
        'variant__attribute_values__value',
        # 'variant__color' has been REMOVED because the Variant model now uses dynamic JSON 'attributes'
        'variant__product__name',  # Cross the relationships to search the parent Product name
        'location__name'           # Search by Warehouse/Store location name
    ]

    def get_queryset(self):
        # 🌟 select_related keeps it fast, filter() hides the deleted items!
        return Stock.objects.select_related('variant__product', 'location').filter(
            variant__product__is_active=True
        ).annotate(stock_status=Case(
            When(quantity_on_hand__lte=F('low_stock_threshold'), then=Value(0)),
            default=Value(1), output_field=IntegerField(),
        )).order_by('variant__product__name', '-id')

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        """Receive stock without losing counts on concurrent receipts.

        Like the original API, POST for an existing variant/location ADDS
        to that row. Reject zero/negative counts; never use this endpoint for
        supplier returns (use the audited purchasing dispatch endpoint).
        """
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        attrs = serializer.validated_data
        incoming = attrs.get("quantity_on_hand", 0)
        if incoming <= 0:
            raise ValidationError({
                "quantity_on_hand": "Provide a strictly positive received quantity."
            })

        stock, created = Stock.objects.get_or_create(
            variant=attrs["variant"],
            location=attrs["location"],
            defaults={
                "quantity_on_hand": incoming,
                "low_stock_threshold": attrs.get("low_stock_threshold", 5),
            },
        )
        if created:
            return Response(self.get_serializer(stock).data, status=status.HTTP_201_CREATED)

        # PostgreSQL atomic increment: protect other receipts / sale / return
        # updates even if they happen in other requests at the same time.
        Stock.objects.filter(pk=stock.pk).update(
            quantity_on_hand=F("quantity_on_hand") + incoming
        )
        stock.refresh_from_db()
        return Response(self.get_serializer(stock).data, status=status.HTTP_200_OK)
