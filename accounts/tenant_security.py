"""Tenant-aware refresh and account permissions (kept separate from the default auth class)."""
from rest_framework.permissions import BasePermission
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.views import TokenRefreshView
from .tenant_authentication import (
    SCHEMA_CLAIM, ID_CLAIM, bind_token, require_tenant, TenantJWTAuthentication,
)

class TenantTokenRefreshSerializer(TokenRefreshSerializer):
    def validate(self, attrs):
        # Validate signature, type and expiry before reading claims.
        token = self.token_class(attrs["refresh"])
        require_tenant(token)
        # Reject invalid/missing/inactive users and password-changed tokens using
        # SimpleJWT's own user/password verification before any rotation.
        user = TenantJWTAuthentication().get_user(token)
        # Keep claims current for the UI, not for server-side authorization.
        token["username"] = user.username
        token["role"] = user.role
        token["email"] = user.email
        # Preserve SimpleJWT's existing refresh/rotation/blacklist policy.
        return super().validate({**attrs, "refresh": str(token)})

class TenantTokenRefreshView(TokenRefreshView):
    serializer_class = TenantTokenRefreshSerializer

class IsBusinessAdmin(BasePermission):
    message = "Only a business administrator can manage staff accounts."

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        return bool(user and user.is_authenticated and user.is_active and
                    getattr(user, "role", None) == "ADMIN")

class SelfServiceResetDisabled(BasePermission):
    """Temporary safety gate while a tenant-scoped OTP workflow is designed."""
    message = "Self-service password reset is disabled. Contact your business administrator."

    def has_permission(self, request, view):
        return False
