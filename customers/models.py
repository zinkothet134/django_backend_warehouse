
from django.db import models
from django_tenants.models import TenantMixin, DomainMixin

class Client(TenantMixin):
    # The 'schema_name' field is automatically provided by TenantMixin
    name = models.CharField(max_length=100)

    # CHUE_BUSINESS_BRANDING_V1 — public platform administrator manages these.
    branding_customized = models.BooleanField(default=False, help_text="Enable the custom receipt and browser branding below. Unchecked preserves legacy storea branding or uses the tenant name.")
    business_name = models.CharField(max_length=150, blank=True, default="")
    business_description = models.CharField(max_length=200, blank=True, default="")
    business_contact = models.CharField(max_length=200, blank=True, default="")
    business_address = models.CharField(max_length=300, blank=True, default="")
    business_address_my = models.CharField(max_length=300, blank=True, default="")
    business_logo_url = models.URLField(max_length=500, blank=True, default="", help_text="Optional HTTPS public image URL, browser branding only.")
    business_footer = models.CharField(max_length=200, blank=True, default="")
    business_footer_my = models.CharField(max_length=200, blank=True, default="")
    paid_until = models.DateField(null=True, blank=True)
    on_trial = models.BooleanField(default=True)
    created_on = models.DateField(auto_now_add=True)

    # Automatically drop schema if the tenant is deleted (optional but helpful in dev)
    auto_drop_schema = True 
    auto_create_schema = True

    def __str__(self):
        return self.name

class Domain(DomainMixin):
    # The 'domain' and 'is_primary' fields are automatically provided by DomainMixin
    # The 'tenant' foreign key is also automatically provided
    pass