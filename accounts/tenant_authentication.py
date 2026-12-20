"""Tenant-bound JWT authentication and restricted staff management.

Server-selected django-tenants connection identity is authoritative. Never use a
caller-supplied tenant ID or header. Missing/legacy claims fail closed.
"""
from django.db import connection
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import AuthenticationFailed, InvalidToken

SCHEMA_CLAIM = "tenant_schema"
ID_CLAIM = "tenant_id"

def tenant_identity():
    tenant = getattr(connection, "tenant", None)
    schema = getattr(connection, "schema_name", None)
    pk = getattr(tenant, "pk", None)
    if not schema or pk is None or getattr(tenant, "schema_name", None) != schema:
        raise InvalidToken("No valid tenant context. Sign in on your business URL.")
    return schema, str(pk)

def bind_token(token):
    schema, tenant_id = tenant_identity()
    token[SCHEMA_CLAIM] = schema
    token[ID_CLAIM] = tenant_id
    return token

def require_tenant(token):
    schema, tenant_id = tenant_identity()
    if token.get(SCHEMA_CLAIM) != schema or token.get(ID_CLAIM) != tenant_id:
        raise InvalidToken("Token is not valid for this business. Sign in again.")

class TenantJWTAuthentication(JWTAuthentication):
    def get_validated_token(self, raw_token):
        token = super().get_validated_token(raw_token)
        require_tenant(token)
        return token

    def get_user(self, validated_token):
        # Defense in depth, and used directly by refresh below.
        require_tenant(validated_token)
        user = super().get_user(validated_token)
        if not user.is_active:
            raise AuthenticationFailed("Account is inactive.")
        return user

