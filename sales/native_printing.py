"""Opt-in local proof of concept; do not enable on production yet."""
import base64
import logging
import os
import uuid
from django.shortcuts import get_object_or_404
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from .models import Order
from .printing import allowed_staff, snapshot, receipt_balance_option
from .receipt_renderer import render_receipt

logger = logging.getLogger(__name__)

class NativeReceipt(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        allowed_staff(request)
        if not request.user.is_active or not (request.user.is_superuser or request.user.role == 'ADMIN'):
            raise PermissionDenied('Administrator required for native printing pilot.')
        if os.environ.get('CHUE_NATIVE_PRINT_PILOT') != '1':
            return Response({'detail': 'Native printing pilot disabled.'}, status=503)
        try:
            request_id = str(uuid.UUID(str(request.data.get('request_id', ''))))
        except (ValueError, TypeError):
            raise ValidationError('Valid request_id required.')
        language = request.data.get('language', 'my')
        if language not in ('en', 'my'):
            raise ValidationError('Unsupported receipt language.')
        order = get_object_or_404(Order, pk=order_id)
        if order.status != 'COMPLETED':
            raise ValidationError('Only completed sales can be printed.')
        include_customer_balance = receipt_balance_option(request)
        width = request.data.get("width", 384)
        if type(width) is not int or width not in (384, 576):
            raise ValidationError("Unsupported receipt width.")
        try:
            data = render_receipt({**snapshot(order, include_customer_balance=include_customer_balance), 'language': language}, width=width)
        except Exception:
            logger.exception('Native receipt rendering failed')
            return Response({'detail': 'Receipt rendering failed. No print job was queued.'}, status=503)
        response = Response({'order_id': order.pk, 'request_id': request_id, 'format': 'escpos-base64', 'width': width, 'data': base64.b64encode(data).decode('ascii')})
        response['Cache-Control'] = 'no-store'
        return response
