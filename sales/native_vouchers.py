"""Local pilot: render existing voucher; never queue or mutate business records."""
import base64
import logging
import os
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from .printing import tenant_only
from .vouchers import KINDS, VoucherRequest, build_snapshot
from .voucher_renderer import render_voucher

logger = logging.getLogger(__name__)

class NativeVoucher(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, kind, record_id):
        tenant_only()
        if not (request.user.is_active and (request.user.is_superuser or getattr(request.user, 'role', None) == 'ADMIN')):
            raise PermissionDenied('Business administrator required.')
        if os.environ.get('CHUE_NATIVE_PRINT_PILOT') != '1':
            return Response({'detail': 'Native printing pilot disabled.'}, status=503)
        if kind not in KINDS:
            raise ValidationError('Unsupported voucher type.')
        s = VoucherRequest(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        order_id, doc = build_snapshot(kind, record_id)
        width = request.data.get("width", 384)
        if type(width) is not int or width not in (384, 576):
            raise ValidationError("Unsupported receipt width.")
        try:
            data = render_voucher({**doc, 'language': d['language']}, width=width)
        except Exception:
            logger.exception('Native voucher rendering failed')
            return Response({'detail': 'Voucher rendering failed. No print job was queued.'}, status=503)
        response = Response({'voucher_kind': kind, 'record_id': record_id, 'order_id': order_id,
                             'language': d['language'], 'request_id': str(d['request_id']),
                             'format': 'escpos-base64', 'width': width,
                             'data': base64.b64encode(data).decode('ascii')})
        response['Cache-Control'] = 'no-store'
        return response
