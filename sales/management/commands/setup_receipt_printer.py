import hashlib
import secrets
from django.core.management.base import BaseCommand, CommandError
from django_tenants.utils import schema_context, get_tenant_model, get_public_schema_name
from sales.models import ReceiptPrinter

class Command(BaseCommand):
    help = "Create or rotate the single receipt agent token for a tenant."
    def add_arguments(self, parser):
        parser.add_argument("schema")
    def handle(self, *args, **options):
        schema = options["schema"]
        if schema == get_public_schema_name() or not get_tenant_model().objects.filter(schema_name=schema).exists():
            raise CommandError("Choose an existing non-public tenant schema.")
        token = secrets.token_urlsafe(48)
        with schema_context(schema):
            ReceiptPrinter.objects.update_or_create(name="default", defaults={"token_hash": hashlib.sha256(token.encode()).hexdigest(), "enabled": True})
        self.stdout.write("Copy this token privately to your print agent. Previous token is now invalid:")
        self.stdout.write(token)
