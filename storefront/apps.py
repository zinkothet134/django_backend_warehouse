from django.apps import AppConfig


class StorefrontConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "storefront"
    verbose_name = "Online Shop"

    def ready(self):
        from corsheaders.signals import check_request_enabled
        from .cors import allow_shop_origin
        check_request_enabled.connect(allow_shop_origin, dispatch_uid="chue-storefront-cors")
