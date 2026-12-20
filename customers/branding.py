"""Public display metadata only. No customer, staff, or transaction data."""
import os
from urllib.parse import urlsplit
from django.db import connection
from django_tenants.utils import get_public_schema_name, get_tenant_model, schema_context

DEFAULT_FOOTER = "Thank you for shopping with us!"
DEFAULT_FOOTER_MY = "ဝယ်ယူအားပေးမှုကို ကျေးဇူးတင်ပါသည်။"


def https_logo(value):
    try:
        u = urlsplit(value)
        return value if u.scheme == "https" and u.hostname and not u.username and not u.password else ""
    except (ValueError, TypeError):
        return ""


def profile_for(client):
    """Never use storea defaults for another schema, including empty custom fields."""
    result = {
        "name": client.name,
        "description": "", "contact": "", "address": "", "address_my": "",
        "logo_url": "", "footer": DEFAULT_FOOTER, "footer_my": DEFAULT_FOOTER_MY,
    }
    if client.branding_customized:
        result.update(
            name=client.business_name.strip() or client.name,
            description=client.business_description,
            contact=client.business_contact,
            address=client.business_address,
            address_my=client.business_address_my or client.business_address,
            logo_url=https_logo(client.business_logo_url),
            footer=client.business_footer or DEFAULT_FOOTER,
            footer_my=client.business_footer_my or client.business_footer or DEFAULT_FOOTER_MY,
        )
    elif client.schema_name == "storea":
        result.update(
            name=os.environ.get("SHOP_NAME", "ကိုသက်+မခိုင်"),
            description=os.environ.get("SHOP_DESCRIPTION", "ဖိနပ်လက်ကားဆိုင်"),
            contact=os.environ.get("SHOP_CONTACT", "Viber: 09459839351 / 09256412616"),
            address=os.environ.get("SHOP_ADDRESS", "Pyigyidagon Tsp, 53 Street, 128X129 Street, MDY, MMR"),
            address_my=os.environ.get("SHOP_ADDRESS_MM", "ပြည်ကြီးတံခွန်မြို့နယ်၊ ၅၃ လမ်း၊ ၁၂၈ နှင့် ၁၂၉ လမ်းကြား၊ မန္တလေး။"),
        )
    return result


def current_branding():
    """Resolve only the active server-selected schema; no tenant ID from the caller."""
    schema = connection.schema_name
    public = get_public_schema_name()
    if schema == public:
        return dict(name="POS", description="", contact="", address="", address_my="",
                    logo_url="", footer=DEFAULT_FOOTER, footer_my=DEFAULT_FOOTER_MY)
    if not schema:
        raise RuntimeError("Tenant context is missing")
    with schema_context(public):
        client = get_tenant_model().objects.get(schema_name=schema)
        return profile_for(client)
