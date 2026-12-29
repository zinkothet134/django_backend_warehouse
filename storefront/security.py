"""Storefront access is deliberately independent of staff JWT accounts."""
import hashlib
import re
import secrets
import uuid
from django.core import signing
from django.db import connection
from rest_framework.exceptions import APIException, NotFound

from .models import WholesaleAccess

TOKEN_AGE_SECONDS = 2 * 60 * 60
TOKEN_SALT = "chue.storefront.wholesale.v1"
CODE_PATTERN = re.compile(r"CHUE-[A-Za-z0-9_-]{32}\Z")


class InvalidShopAccess(APIException):
    status_code = 401
    default_detail = "Wholesale access is invalid, expired or not approved."
    default_code = "invalid_shop_access"


def current_schema():
    schema = getattr(connection, "schema_name", None)
    tenant = getattr(connection, "tenant", None)
    if not schema or schema == "public" or getattr(tenant, "schema_name", None) != schema or not getattr(tenant, "pk", None):
        raise NotFound("Shop unavailable.")
    return schema


def can_manage(request):
    try:
        current_schema()
    except NotFound:
        return False
    user = request.user
    return bool(user.is_authenticated and user.is_active and user.is_staff and
                (user.is_superuser or getattr(user, "role", None) == "ADMIN"))


def digest(code):
    # The generated code has 192 bits of random entropy, unlike a customer password or PIN.
    return hashlib.sha256(code.encode("ascii")).hexdigest()


def rotate_code(access):
    code = "CHUE-" + secrets.token_urlsafe(24)
    access.code_digest = digest(code)
    access.version = uuid.uuid4()
    return code


def exchange_code(code):
    schema = current_schema()
    if not isinstance(code, str) or not CODE_PATTERN.fullmatch(code):
        raise InvalidShopAccess()
    access = WholesaleAccess.objects.filter(approved=True, code_digest=digest(code)).only("pk", "version").first()
    if not access:
        raise InvalidShopAccess()
    return signing.dumps({"tenant": schema, "access": access.pk, "version": str(access.version)}, salt=TOKEN_SALT)


def wholesale_access(request, lock=False):
    header = request.headers.get("Authorization")
    if header is None:
        return None
    schema = current_schema()
    parts = header.split()
    if len(parts) != 2 or parts[0] != "Shop" or len(parts[1]) > 1024:
        raise InvalidShopAccess()
    try:
        data = signing.loads(parts[1], salt=TOKEN_SALT, max_age=TOKEN_AGE_SECONDS)
        if not isinstance(data, dict) or data.get("tenant") != schema:
            raise InvalidShopAccess()
        access_id = data.get("access")
        version = uuid.UUID(data.get("version", ""))
        if not isinstance(access_id, int) or access_id < 1:
            raise InvalidShopAccess()
    except (signing.BadSignature, ValueError, TypeError, AttributeError, OverflowError):
        raise InvalidShopAccess() from None
    qs = WholesaleAccess.objects.filter(pk=access_id, approved=True, version=version)
    access = (qs.select_for_update() if lock else qs).first()
    if not access:
        raise InvalidShopAccess()
    return access


def wholesale_authorized(request):
    return wholesale_access(request) is not None
