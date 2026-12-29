from django.conf import settings


def allow_shop_origin(sender, request, **kwargs):
    # Only extend CORS for the customer API. The existing staff CORS rules are unchanged.
    return (
        request.path.startswith("/api/shop/")
        and request.headers.get("Origin") in getattr(settings, "SHOP_FRONTEND_ORIGINS", ())
    )
