"""Security tests. Unit tests require no database.
Integration class uses synthetic data in the disposable LOCAL Django test DB.
Never run integration tests against a production database.
"""
from types import SimpleNamespace
from unittest.mock import patch
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.db import connection
from django.contrib.auth import get_user_model
from django.urls import resolve
from django_tenants.utils import tenant_context
from rest_framework.test import APIClient
from rest_framework.settings import api_settings
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken
from . import tenant_security as sec
from . import tenant_authentication as ta

def fake_connection(schema, pk):
    return SimpleNamespace(schema_name=schema, tenant=SimpleNamespace(schema_name=schema, pk=pk))

class TenantSecurityUnitTests(SimpleTestCase):
    def test_matching_and_missing_tenant(self):
        with patch.object(ta, "connection", fake_connection("a", 7)):
            token=sec.bind_token({})
            self.assertEqual(token, {"tenant_schema":"a","tenant_id":"7"})
            sec.require_tenant(token)
            with self.assertRaises(InvalidToken): sec.require_tenant({})
        with patch.object(ta, "connection", fake_connection("b", 8)):
            with self.assertRaises(InvalidToken): sec.require_tenant(token)
        with patch.object(ta, "connection", fake_connection("a", 9)):
            with self.assertRaises(InvalidToken): sec.require_tenant(token)
        with patch.object(ta, "connection", fake_connection("a", None)):
            with self.assertRaises(InvalidToken): sec.bind_token({})

    def test_signed_access_rejected_before_user_lookup(self):
        with patch.object(ta, "connection", fake_connection("a", 7)):
            signed=sec.bind_token(AccessToken())
            signed["user_id"]="42"
            raw=str(signed).encode()
        with patch.object(ta, "connection", fake_connection("b", 8)):
            with patch.object(JWTAuthentication,"get_user") as lookup:
                with self.assertRaises(InvalidToken): sec.TenantJWTAuthentication().get_validated_token(raw)
                with self.assertRaises(InvalidToken): sec.TenantJWTAuthentication().get_user(signed)
                lookup.assert_not_called()
        with patch.object(ta, "connection", fake_connection("a", 7)):
            self.assertEqual(sec.TenantJWTAuthentication().get_validated_token(raw).get("tenant_id"),"7")

    def test_refresh_rejects_other_business_before_user_lookup(self):
        # Simulate signature validation at the token_class boundary. Real signed
        # token refresh and password revocation are exercised in DB tests.
        token={"tenant_schema":"a","tenant_id":"7","user_id":"42"}
        s=sec.TenantTokenRefreshSerializer()
        with patch.object(ta,"connection",fake_connection("b",8)), \
             patch.object(s,"token_class",return_value=token), \
             patch.object(JWTAuthentication,"get_user") as lookup, \
             patch.object(TokenRefreshSerializer,"validate") as refresh:
            with self.assertRaises(InvalidToken): s.validate({"refresh":"fixture"})
            lookup.assert_not_called()
            refresh.assert_not_called()

    def test_permissions_and_url_wiring(self):
        self.assertIn(sec.TenantJWTAuthentication, api_settings.DEFAULT_AUTHENTICATION_CLASSES)
        for role,allowed in (("ADMIN",True),("SALES",False),("CASHIER",False),("WAREHOUSE",False)):
            req=SimpleNamespace(user=SimpleNamespace(is_authenticated=True,is_active=True,role=role))
            self.assertEqual(sec.IsBusinessAdmin().has_permission(req,None),allowed)
            self.assertFalse(sec.SelfServiceResetDisabled().has_permission(req,None))
        for url in ("/api/accounts/login/refresh/","/api/accounts/token/refresh/"):
            view=resolve(url,urlconf="footwear_erp.urls_tenant").func
            self.assertIs(view.cls,sec.TenantTokenRefreshView)

@override_settings(ALLOWED_HOSTS=["phase3a.test","phase3b.test"])
class TenantSecurityIntegrationTests(TransactionTestCase):
    # Django creates/destroys the disposable test DB, not existing business DB.
    def setUp(self):
        super().setUp()
        cfg=connection.settings_dict
        if cfg.get("HOST") not in ("127.0.0.1","localhost","::1","") or cfg.get("NAME")!="test_footwear_pos_dev":
            self.fail("Safety stop: integration test requires the local disposable test_footwear_pos_dev database.")
        from customers.models import Client as Business, Domain
        connection.set_schema_to_public()
        self.a=Business.objects.create(schema_name="phase3a_test",name="Synthetic A")
        self.b=Business.objects.create(schema_name="phase3b_test",name="Synthetic B")
        Domain.objects.create(domain="phase3a.test",tenant=self.a,is_primary=True)
        Domain.objects.create(domain="phase3b.test",tenant=self.b,is_primary=True)
        User=get_user_model()
        self.password="Test-only-tenant-a-137!"
        for tenant,username in ((self.a,"synthetic_admin_a"),(self.b,"synthetic_admin_b")):
            with tenant_context(tenant):
                # Same PK in two schemas intentionally tests collision protection.
                User.objects.create_user(pk=100,username=username,email="admin@example.test",password=self.password,role="ADMIN")
                User.objects.create_user(pk=101,username="synthetic_cashier",email="cashier@example.test",password=self.password,role="CASHIER")
        self.c=APIClient()

    def tearDown(self):
        connection.set_schema_to_public()
        super().tearDown()

    def sign_in(self,host,username):
        r=self.c.post("/api/accounts/login/",{"username":username,"password":self.password},
                      format="json",HTTP_HOST=host)
        self.assertEqual(r.status_code,200)
        return r.data

    def denied(self,r):
        self.assertIn(r.status_code,(401,403))

    def test_two_businesses_and_roles(self):
        a,b="phase3a.test","phase3b.test"
        tokens=self.sign_in(a,"synthetic_admin_a")
        token=tokens["access"]; refresh=tokens["refresh"]
        decoded=AccessToken(token)
        self.assertEqual(decoded[sec.SCHEMA_CLAIM],self.a.schema_name)
        self.assertEqual(decoded[sec.ID_CLAIM],str(self.a.pk))
        auth={"HTTP_AUTHORIZATION":"Bearer "+token}
        r=self.c.get("/api/accounts/me/",HTTP_HOST=a,**auth)
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.data["username"],"synthetic_admin_a")
        self.denied(self.c.get("/api/accounts/me/",HTTP_HOST=b,**auth))
        self.denied(self.c.get("/api/accounts/staff/",HTTP_HOST=b,**auth))
        for url in ("/api/accounts/login/refresh/","/api/accounts/token/refresh/"):
            self.denied(self.c.post(url,{"refresh":refresh},format="json",HTTP_HOST=b))
            # Fresh refresh per alias so rotation/blacklist settings remain valid.
            fresh=self.sign_in(a,"synthetic_admin_a")["refresh"]
            r=self.c.post(url,{"refresh":fresh},format="json",HTTP_HOST=a)
            self.assertEqual(r.status_code,200)
            self.assertEqual(AccessToken(r.data["access"])[sec.ID_CLAIM],str(self.a.pk))
        tb=self.sign_in(b,"synthetic_admin_b")["access"]
        self.denied(self.c.get("/api/accounts/me/",HTTP_HOST=a,HTTP_AUTHORIZATION="Bearer "+tb))
        with tenant_context(self.a):
            legacy=RefreshToken.for_user(get_user_model().objects.get(pk=100))
        self.denied(self.c.get("/api/accounts/me/",HTTP_HOST=a,HTTP_AUTHORIZATION="Bearer "+str(legacy.access_token)))
        self.denied(self.c.post("/api/accounts/login/refresh/",{"refresh":str(legacy)},format="json",HTTP_HOST=a))
        self.denied(self.c.post("/api/accounts/register/",{"username":"blocked","password":self.password,"role":"ADMIN"},format="json",HTTP_HOST=a))
        cashier=self.sign_in(a,"synthetic_cashier")["access"]
        cauth={"HTTP_AUTHORIZATION":"Bearer "+cashier}
        self.denied(self.c.post("/api/accounts/register/",{"username":"blocked","password":self.password,"role":"ADMIN"},format="json",HTTP_HOST=a,**cauth))
        self.denied(self.c.get("/api/accounts/staff/",HTTP_HOST=a,**cauth))
        self.assertEqual(self.c.get("/api/accounts/staff/",HTTP_HOST=a,**auth).status_code,200)
        for url in ("/api/accounts/password-reset/","/api/accounts/password-reset-confirm/"):
            self.denied(self.c.post(url,{},format="json",HTTP_HOST=a))
        # Branding is intentionally public, but not shared between tenant hosts.
        self.assertEqual(self.c.get("/api/accounts/business-branding/",HTTP_HOST=a).json()["name"],"Synthetic A")
        self.assertEqual(self.c.get("/api/accounts/business-branding/",HTTP_HOST=b).json()["name"],"Synthetic B")
        # Password change invalidates existing token in its own business.
        changed=self.sign_in(a,"synthetic_admin_a")
        with tenant_context(self.a):
            user=get_user_model().objects.get(pk=100)
            user.set_password("Different-test-password-731!")
            user.save(update_fields=["password"])
        self.denied(self.c.get("/api/accounts/me/",HTTP_HOST=a,HTTP_AUTHORIZATION="Bearer "+changed["access"]))
        self.denied(self.c.post("/api/accounts/token/refresh/",{"refresh":changed["refresh"]},format="json",HTTP_HOST=a))
