"""Run only against the disposable local development PostgreSQL test database."""
from datetime import timedelta
from decimal import Decimal as D
from io import BytesIO
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from django_tenants.utils import tenant_context
from PIL import Image
from rest_framework.test import APIRequestFactory, force_authenticate

from customers.models import Client, Domain
from products.models import Brand, Category, Product, ProductVariant
from .models import Supplier, PurchaseOrder, PurchaseOrderItem, SupplierPayment, SupplierOpeningBalanceEntry, SupplierPaymentProof
from .serializers import SupplierPaymentSerializer
from .statement import SupplierStatement, SupplierProof, SupplierStatementChoices, SupplierSelectedStatement, build_statement, TZ


@override_settings(ALLOWED_HOSTS=["statement-a.test", "statement-b.test"])
class SupplierStatementTests(TransactionTestCase):
    def setUp(self):
        cfg = connection.settings_dict
        if cfg.get("HOST") not in ("127.0.0.1", "localhost", "::1", "") or cfg.get("NAME") != "test_footwear_pos_dev":
            self.fail("Safety stop: use disposable local test_footwear_pos_dev only.")
        connection.set_schema_to_public()
        self.tenants = []
        for suffix in ("a", "b"):
            t = Client.objects.create(schema_name=f"statement_{suffix}_test", name=f"Shop {suffix}")
            self.tenants.append(t)
            Domain.objects.create(tenant=t, domain=f"statement-{suffix}.test", is_primary=True)
            with tenant_context(t):
                User = get_user_model()
                User.objects.create_superuser(username="admin", password="local-test-only!", email="admin@example.test", role="ADMIN")
                User.objects.create_user(username="cashier", password="local-test-only!", role="CASHIER", is_staff=True)
                Supplier.objects.create(pk=1, name=f"Supplier {suffix}", email="supplier@example.test")
                Supplier.objects.create(pk=2, name="Other", email="other@example.test")
        self.today = timezone.localdate(timezone=TZ)
        self.factory = APIRequestFactory()

    def tearDown(self):
        connection.set_schema_to_public()
        for tenant in getattr(self, "tenants", []):
            tenant.delete(force_drop=True)
        super().tearDown()

    def order(self, status="RECEIVED", verified=True, supplier_id=1):
        brand, _ = Brand.objects.get_or_create(name="Test")
        category, _ = Category.objects.get_or_create(name="Test")
        product, _ = Product.objects.get_or_create(name="Test shoe", brand=brand, category=category)
        variant, _ = ProductVariant.objects.get_or_create(product=product, sku="STAT-SKU", defaults={"wholesale_price":100,"retail_price":120})
        po = PurchaseOrder.objects.create(supplier_id=supplier_id, status=status, payment_tracking_verified=verified)
        PurchaseOrderItem.objects.create(purchase_order=po, product_variant=variant, quantity=10, unit_cost=D("1000.25"))
        return po

    def payment(self, po, amount="2000.50"):
        return SupplierPayment.objects.create(purchase_order=po, amount=D(amount), paid_on=self.today, method="KPAY", reference=str(uuid4()))

    def paper(self, kind, before, delta, after, day, method=""):
        return SupplierOpeningBalanceEntry.objects.create(supplier_id=1, kind=kind, before=D(before), delta=D(delta), after=D(after), as_of=day,
            notes="Paper book", actor="Admin", reference=uuid4(), payment_method=method)

    def request(self, view, method="get", role="admin", data=None, **kwargs):
        req = getattr(self.factory,method)("/", data=data or {}, **({"format":"json" if view is SupplierSelectedStatement else "multipart"} if method=="post" else {}))
        force_authenticate(req,user=get_user_model().objects.get(username=role))
        return view.as_view()(req,**kwargs)

    def image(self, color="white"):
        buf = BytesIO()
        Image.new("RGB",(40,60),color).save(buf,"PNG")
        return SimpleUploadedFile("transfer.png",buf.getvalue(),content_type="image/png")

    def test_reconciles_opening_purchases_payments_and_unverified(self):
        with tenant_context(self.tenants[0]):
            yesterday = self.today-timedelta(days=1)
            self.paper("OPENING","0","50000","50000",yesterday)
            self.paper("PAYMENT","50000","-5000","45000",self.today,"BANK")
            po = self.order()
            self.payment(po)
            unknown = self.order(verified=False)
            self.order(status="DRAFT")
            result = build_statement(1,self.today,self.today)
            s = result["summary"]
            self.assertEqual(s["opening"],"50000.00")
            self.assertEqual(s["payments"],"7000.50")
            self.assertEqual(s["current_due"],"53002.00")
            self.assertEqual(s["closing"],"53002.00")
            self.assertEqual(s["purchases"],"10002.50")
            self.assertEqual(result["orders"][0]["items"][0]["name"],"Test shoe")
            self.assertEqual(result["unverified"][0]["id"],unknown.pk)
            self.assertFalse(result["balance_mismatch"])
            self.assertEqual(SupplierPayment.objects.count(),1)

    def test_proof_upload_download_retry_and_scope(self):
        with tenant_context(self.tenants[0]):
            po=self.order()
            payment=self.payment(po)
            args={"supplier_id":1,"kind":"po","payment_id":payment.pk}
            self.assertEqual(self.request(SupplierProof,"post",data={"image":self.image()},**args).status_code,201)
            self.assertEqual(self.request(SupplierProof,"post",data={"image":self.image()},**args).status_code,200)
            self.assertEqual(self.request(SupplierProof,"post",data={"image":self.image("red")},**args).status_code,409)
            response=self.request(SupplierProof,**args)
            self.assertEqual(response.status_code,200)
            self.assertEqual(response["Content-Type"],"image/jpeg")
            self.assertIn("no-store",response["Cache-Control"])
            self.assertEqual(self.request(SupplierProof,role="cashier",**args).status_code,403)
            self.assertEqual(self.request(SupplierProof,**{**args,"supplier_id":2}).status_code,404)
            self.assertEqual(SupplierPaymentProof.objects.count(),1)
            self.assertEqual(SupplierPayment.objects.get(pk=payment.pk).amount,D("2000.50"))
            self.assertTrue(next(e for e in build_statement(1,self.today,self.today)["events"] if e["kind"]=="PO_PAYMENT")["proof_available"])
        with tenant_context(self.tenants[1]):
            self.assertEqual(self.request(SupplierProof,**args).status_code,404)
            self.assertEqual(SupplierPaymentProof.objects.count(),0)

    def test_paper_payment_proof_and_invalid_upload(self):
        with tenant_context(self.tenants[0]):
            opening=self.paper("OPENING","0","100","100",self.today)
            paid=self.paper("PAYMENT","100","-10","90",self.today,"KPAY")
            args={"supplier_id":1,"kind":"opening","payment_id":paid.pk}
            self.assertEqual(self.request(SupplierProof,"post",data={"image":SimpleUploadedFile("bad.png",b"not an image")},**args).status_code,400)
            self.assertEqual(self.request(SupplierProof,"post",data={"image":self.image()},**{**args,"payment_id":opening.pk}).status_code,404)
            self.assertEqual(self.request(SupplierProof,"post",data={"image":self.image()},**args).status_code,201)
            self.assertEqual(self.request(SupplierProof,**args).status_code,200)
            self.assertEqual(build_statement(1,self.today,self.today)["summary"]["current_due"],"90.00")

    def test_statement_permissions_dates_and_tenant(self):
        with tenant_context(self.tenants[0]):
            self.order()
            self.assertEqual(self.request(SupplierStatement,role="cashier",supplier_id=1).status_code,403)
            self.assertEqual(self.request(SupplierStatement,supplier_id=1,data={"start":"2020-01-01","end":"2020-01-01"}).status_code,200)
            self.assertEqual(self.request(SupplierStatement,supplier_id=1,data={"start":"2021-01-01","end":"2020-01-01"}).status_code,400)
        with tenant_context(self.tenants[1]):
            r=self.request(SupplierStatement,supplier_id=1)
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.data["supplier"]["name"],"Supplier b")
            self.assertEqual(r.data["summary"]["current_due"],"0.00")

    def test_payment_serializer_accepts_kpay_and_aya_pay(self):
        with tenant_context(self.tenants[0]):
            for method in ("KPAY","AYA_PAY"):
                serializer=SupplierPaymentSerializer(data={"amount":"10.50","method":method,"paid_on":self.today.isoformat(),"reference":str(uuid4())})
                self.assertTrue(serializer.is_valid(),serializer.errors)

    def test_selected_only_includes_lifetime_payments_and_never_other_pos(self):
        with tenant_context(self.tenants[0]):
            older = self.order()
            older_date = self.today-timedelta(days=40)
            PurchaseOrder.objects.filter(pk=older.pk).update(order_date=timezone.now()-timedelta(days=40))
            payment = self.payment(older, "10002.50")
            SupplierPayment.objects.filter(pk=payment.pk).update(paid_on=older_date)
            chosen = self.order()
            installment = self.payment(chosen, "2000.50")
            ignored = self.order()
            self.payment(ignored, "5000")
            self.order(verified=False)
            self.paper("OPENING","0","40000","40000",older_date)
            self.paper("PAYMENT","40000","-1000","39000",self.today,"BANK")
            r = self.request(SupplierSelectedStatement,"post",data={"po_ids":[older.pk,chosen.pk]},supplier_id=1)
            self.assertEqual(r.status_code,200,r.data)
            data = r.data
            self.assertEqual(data["scope"],"selected")
            self.assertEqual(data["selected_po_ids"],sorted([older.pk,chosen.pk]))
            self.assertFalse(data["includes_paper_balance"])
            self.assertEqual(data["start"],older_date.isoformat())
            self.assertEqual({p["id"] for p in data["orders"]},{older.pk,chosen.pk})
            self.assertEqual({e["po_id"] for e in data["events"]},{older.pk,chosen.pk})
            self.assertEqual(data["summary"]["purchases"],"20005.00")
            self.assertEqual(data["summary"]["payments"],"12003.00")
            self.assertEqual(data["summary"]["current_due"],"8002.00")
            self.assertEqual(data["summary"]["current_opening_due"],"0.00")
            self.assertFalse(data["balance_mismatch"])
            self.assertEqual(PurchaseOrder.objects.count(),4)
            self.assertEqual(SupplierPayment.objects.count(),3)
            self.assertEqual(SupplierPayment.objects.get(pk=installment.pk).amount,D("2000.50"))
            whole = build_statement(1,self.today,self.today)
            self.assertEqual(whole["summary"]["current_due"],"52004.50")

    def test_selection_optional_paper_opening_ledger(self):
        with tenant_context(self.tenants[0]):
            po=self.order()
            self.payment(po)
            self.paper("OPENING","0","50000","50000",self.today-timedelta(days=2))
            self.paper("PAYMENT","50000","-5000","45000",self.today,"BANK")
            plain=build_statement(1,selected_ids=[po.pk])
            with_paper=build_statement(1,selected_ids=[po.pk],include_opening=True)
            self.assertEqual(plain["summary"]["current_due"],"8002.00")
            self.assertEqual(with_paper["summary"]["current_due"],"53002.00")
            self.assertEqual(with_paper["summary"]["paper_payments"],"5000.00")
            self.assertEqual(with_paper["summary"]["paper_adjustments"],"50000.00")
            self.assertTrue(with_paper["includes_paper_balance"])
            self.assertEqual(with_paper["summary"]["opening"],"0.00")
            self.assertEqual({p["id"] for p in with_paper["orders"]},{po.pk})
            self.assertEqual(SupplierOpeningBalanceEntry.objects.count(),2)

    def test_selected_statement_rejects_invalid_and_other_supplier_pos(self):
        with tenant_context(self.tenants[0]):
            valid=self.order()
            bad=[self.order(verified=False), self.order(status="DRAFT"),
                 self.order(status="CANCELLED"), self.order(supplier_id=2)]
            for ids in ([], [valid.pk,valid.pk], [99999999], *([valid.pk,p.pk] for p in bad)):
                r=self.request(SupplierSelectedStatement,"post",data={"po_ids":ids},supplier_id=1)
                self.assertEqual(r.status_code,400,r.data)
            self.assertEqual(self.request(SupplierSelectedStatement,"post",role="cashier",data={"po_ids":[valid.pk]},supplier_id=1).status_code,403)
            self.assertEqual(self.request(SupplierStatementChoices,role="cashier",supplier_id=1).status_code,403)
        with tenant_context(self.tenants[1]):
            self.assertEqual(self.request(SupplierSelectedStatement,"post",data={"po_ids":[valid.pk]},supplier_id=1).status_code,400)

    def test_choice_list_has_all_supplier_pos_no_100_item_cap(self):
        with tenant_context(self.tenants[0]):
            chosen=self.order()
            unknown=self.order(verified=False)
            other=self.order(supplier_id=2)
            PurchaseOrder.objects.bulk_create([PurchaseOrder(supplier_id=1,status="RECEIVED",payment_tracking_verified=True) for _ in range(105)])
            r=self.request(SupplierStatementChoices,supplier_id=1)
            self.assertEqual(r.status_code,200,r.data)
            rows={po["id"]:po for po in r.data["orders"]}
            self.assertEqual(len(rows),107)
            self.assertTrue(rows[chosen.pk]["selectable"])
            self.assertIn("Test shoe",rows[chosen.pk]["products"][0])
            self.assertFalse(rows[unknown.pk]["selectable"])
            self.assertIsNone(rows[unknown.pk]["current_due"])
            self.assertNotIn(other.pk,rows)

    def centre_payload(self, orders=(), opening="0.00", expected_opening="0.00", **overrides):
        rows = [{"po_id": po.pk, "amount": value, "expected_due": str(po.balance_due)} for po, value in orders]
        total = sum((D(r["amount"]) for r in rows), D(opening))
        return dict({"request_id": str(uuid4()), "total_amount": str(total), "method": "KPAY",
            "paid_on": timezone.localdate().isoformat(), "external_reference": "",
            "notes": "Installment", "po_allocations": rows, "opening_amount": opening,
            "expected_opening_due": expected_opening}, **overrides)

    def centre_post(self, payload, image=None, role="admin", supplier_id=1):
        import json
        from .payment_centre import SupplierPaymentCentre
        data = {"payload": json.dumps(payload)}
        if image is not None:
            data["image"] = image
        return self.request(SupplierPaymentCentre, "post", role=role, data=data, supplier_id=supplier_id)

    def test_centre_multi_po_paper_and_statement_proof(self):
        from .models import SupplierPaymentBatch
        from .payment_centre import SupplierPaymentCentre, SupplierBatchProof
        with tenant_context(self.tenants[0]):
            first, second = self.order(), self.order()
            self.paper("OPENING","0","5000","5000",self.today-timedelta(days=1))
            payload = self.centre_payload([(first,"2000.25"),(second,"3000.50")],"1000.25","5000.00",external_reference="K123")
            r = self.centre_post(payload,self.image())
            self.assertEqual(r.status_code,201,r.data)
            self.assertEqual(r.data["total_amount"],"6001.00")
            self.assertTrue(r.data["proof_available"])
            self.assertEqual(first.balance_due,D("8002.25"))
            self.assertEqual(second.balance_due,D("7002.00"))
            self.assertEqual(SupplierPaymentBatch.objects.count(),1)
            self.assertEqual(SupplierPayment.objects.count(),2)
            statement = build_statement(1,selected_ids=[first.pk,second.pk],include_opening=True)
            payments = [e for e in statement["events"] if e["kind"] in ("PO_PAYMENT","OPENING_PAYMENT")]
            self.assertEqual(statement["summary"]["payments"],"6001.00")
            self.assertEqual(statement["summary"]["current_due"],"19004.00")
            self.assertTrue(all(e["proof_available"] and e["reference"]=="K123" for e in payments))
            for e in payments:
                proof = self.request(SupplierProof,supplier_id=1,kind=e["proof_kind"],payment_id=e["payment_id"])
                self.assertEqual(proof.status_code,200)
                self.assertEqual(proof["Cache-Control"],"private, no-store")
            self.assertEqual(self.request(SupplierBatchProof,supplier_id=1,batch_id=r.data["id"]).status_code,200)
            self.assertEqual(self.request(SupplierPaymentCentre,supplier_id=1).data["opening_due"],"3999.75")
            self.assertEqual(self.centre_post(payload).status_code,200)
            self.assertEqual(self.centre_post(payload,self.image()).status_code,200)
            self.assertEqual(self.centre_post(payload,self.image("red")).status_code,409)
            self.assertEqual(self.centre_post(dict(payload,notes="Different")).status_code,409)
            self.assertEqual(SupplierPayment.objects.count(),2)
            self.assertEqual(SupplierOpeningBalanceEntry.objects.count(),2)

    def test_centre_rejects_bad_allocations_atomically(self):
        from .models import SupplierPaymentBatch
        with tenant_context(self.tenants[0]):
            valid=self.order()
            bad=[self.order(status="DRAFT"),self.order(status="CANCELLED"),self.order(supplier_id=2)]
            for po in bad:
                self.assertEqual(self.centre_post(self.centre_payload([(valid,"100"),(po,"100")])).status_code,400)
            unknown=self.order(verified=False)
            base=self.centre_payload([(valid,"100")])
            row={"po_id":unknown.pk,"amount":"100","expected_due":"100"}
            self.assertEqual(self.centre_post(dict(base,po_allocations=[row])).status_code,400)
            self.assertEqual(self.centre_post(dict(base,total_amount="99")).status_code,400)
            self.assertEqual(self.centre_post(dict(base,total_amount="200",po_allocations=base["po_allocations"]*2)).status_code,400)
            self.assertEqual(self.centre_post(dict(base,po_allocations=[dict(base["po_allocations"][0],expected_due="100")] )).status_code,409)
            self.assertEqual(self.centre_post(self.centre_payload([(valid,"20000")])).status_code,400)
            self.assertEqual(self.centre_post(base,SimpleUploadedFile("bad.png",b"bad")).status_code,400)
            self.assertEqual(self.centre_post(base,role="cashier").status_code,403)
            self.assertEqual(SupplierPaymentBatch.objects.count(),0)
            self.assertEqual(SupplierPayment.objects.count(),0)

    def test_centre_opening_only_and_later_attachment(self):
        from .payment_centre import SupplierPaymentCentre, SupplierBatchProof
        with tenant_context(self.tenants[0]):
            self.paper("OPENING","0","1000","1000",self.today-timedelta(days=1))
            payload=self.centre_payload([], "200.50","1000.00",external_reference="BANK001",method="BANK")
            r=self.centre_post(payload)
            self.assertEqual(r.status_code,201,r.data)
            self.assertFalse(r.data["proof_available"])
            self.assertEqual(self.centre_post(dict(payload,request_id=str(uuid4()))).status_code,409)
            self.assertEqual(self.centre_post(self.centre_payload([], "10","799.50",external_reference="BANK001",method="BANK")).status_code,409)
            args={"supplier_id":1,"batch_id":r.data["id"]}
            self.assertEqual(self.request(SupplierBatchProof,**args).status_code,404)
            self.assertEqual(self.request(SupplierBatchProof,"post",data={"image":self.image()},**args).status_code,201)
            self.assertEqual(self.request(SupplierBatchProof,"post",data={"image":self.image()},**args).status_code,200)
            self.assertEqual(self.request(SupplierBatchProof,"post",data={"image":self.image("red")},**args).status_code,409)
            self.assertEqual(self.request(SupplierBatchProof,role="cashier",**args).status_code,403)
            self.assertEqual(self.request(SupplierBatchProof,supplier_id=2,batch_id=r.data["id"]).status_code,404)
            self.assertEqual(self.request(SupplierPaymentCentre,supplier_id=1).data["opening_due"],"799.50")
            self.assertEqual(self.centre_post(self.centre_payload([], "1000","799.50")).status_code,400)
        with tenant_context(self.tenants[1]):
            self.assertEqual(self.request(SupplierBatchProof,**args).status_code,404)
            self.assertEqual(self.request(SupplierPaymentCentre,supplier_id=1).data["history"],[])

    def test_centre_lists_more_than_100_and_excludes_legacy(self):
        from .payment_centre import SupplierPaymentCentre
        with tenant_context(self.tenants[0]):
            for _ in range(102):
                self.order()
            self.order(verified=False)
            self.order(status="DRAFT")
            self.order(supplier_id=2)
            response=self.request(SupplierPaymentCentre,supplier_id=1)
            self.assertEqual(len(response.data["orders"]),102)
            self.assertEqual(response.data["unverified_count"],1)

    def test_centre_stale_paper_rolls_back_po_and_nonstaff_admin_can_pay(self):
        from .models import SupplierPaymentBatch
        with tenant_context(self.tenants[0]):
            User=get_user_model()
            User.objects.create_user(username="pos-admin", password="local-test-only!", role="ADMIN", is_staff=False)
            po=self.order()
            self.paper("OPENING","0","1000","1000",self.today-timedelta(days=1))
            stale=self.centre_payload([(po,"100")],"100","900")
            self.assertEqual(self.centre_post(stale,role="pos-admin").status_code,409)
            self.assertEqual(SupplierPayment.objects.count(),0)
            self.assertEqual(SupplierPaymentBatch.objects.count(),0)
            self.assertEqual(po.balance_due,D("10002.50"))
            good=self.centre_payload([(po,"100")],"100","1000")
            self.assertEqual(self.centre_post(good,role="pos-admin").status_code,201)
            self.assertEqual(po.balance_due,D("9902.50"))
            self.assertEqual(SupplierPaymentBatch.objects.count(),1)

    def test_payable_dashboard_buckets_and_current_balance_rules(self):
        from .payable_dashboard import SupplierPayableDashboard
        with tenant_context(self.tenants[0]):
            overdue, today, upcoming, undated, settled = [self.order() for _ in range(5)]
            for po, due in ((overdue, self.today-timedelta(days=3)), (today, self.today),
                            (upcoming, self.today+timedelta(days=4)), (settled, self.today-timedelta(days=9))):
                PurchaseOrder.objects.filter(pk=po.pk).update(payment_due_date=due)
            self.payment(overdue,"2000.50")
            self.payment(settled,"10002.50")
            self.order(verified=False)
            self.order(status="DRAFT")
            self.order(status="CANCELLED")
            self.paper("OPENING","0","5000","5000",self.today-timedelta(days=1))
            self.paper("PAYMENT","5000","-1000","4000",self.today,"BANK")
            response = self.request(SupplierPayableDashboard, data={"start":self.today.isoformat(),"end":self.today.isoformat()})
            self.assertEqual(response.status_code,200,response.data)
            s=response.data["summary"]
            self.assertEqual(s["overdue"],"8002.00")
            self.assertEqual(s["due_today"],"10002.50")
            self.assertEqual(s["upcoming"],"10002.50")
            self.assertEqual(s["undated_po"],"10002.50")
            self.assertEqual(s["opening_due"],"4000.00")
            self.assertEqual(s["total_due"],"42009.50")
            self.assertEqual(s["undated_total"],"14002.50")
            self.assertEqual(s["unverified_po_count"],1)
            self.assertEqual(s["overdue_po_count"],1)
            self.assertEqual(s["open_po_count"],4)
            self.assertEqual(s["period_paid"],"13003.00")
            self.assertEqual(response.data["open_orders"][0]["days_overdue"],3)
            self.assertEqual({p["id"] for p in response.data["open_orders"]},{overdue.pk,today.pk,upcoming.pk,undated.pk})
            self.assertEqual(response["Cache-Control"],"private, no-store")
            supplier = next(r for r in response.data["suppliers"] if r["id"]==1)
            from .opening_balance import balances
            self.assertEqual(D(supplier["total_due"]),balances(Supplier.objects.get(pk=1))[2])
            # A historical period never reinterprets current payable as a past balance.
            historical = (self.today-timedelta(days=20)).isoformat()
            old = self.request(SupplierPayableDashboard,data={"start":historical,"end":historical}).data
            self.assertEqual(old["summary"]["total_due"],s["total_due"])
            self.assertEqual(old["summary"]["period_paid"],"0.00")

    def test_payable_dashboard_multi_po_allocations_count_only_once(self):
        from .payable_dashboard import SupplierPayableDashboard
        from .models import SupplierPaymentBatch
        with tenant_context(self.tenants[0]):
            first, second = self.order(), self.order()
            self.paper("OPENING","0","5000","5000",self.today-timedelta(days=2))
            result=self.centre_post(self.centre_payload([(first,"1000.25"),(second,"2000.50")],"500.25","5000.00",method="KPAY"))
            self.assertEqual(result.status_code,201,result.data)
            # Historical acknowledgement is part of the current PO balance but not period payments.
            SupplierPayment.objects.create(purchase_order=first,amount=D("100"),paid_on=self.today,method="CASH",reference=str(uuid4()),is_opening_record=True)
            SupplierPayment.objects.create(purchase_order=second,amount=D("50"),paid_on=self.today-timedelta(days=1),method="BANK",reference=str(uuid4()))
            r=self.request(SupplierPayableDashboard,data={"start":self.today.isoformat(),"end":self.today.isoformat()})
            self.assertEqual(r.status_code,200,r.data)
            s=r.data["summary"]
            self.assertEqual(s["period_po_paid"],"3000.75")
            self.assertEqual(s["period_opening_paid"],"500.25")
            self.assertEqual(s["period_paid"],"3501.00")
            self.assertEqual(s["excluded_legacy_paid"],"100.00")
            methods={m["method"]:m for m in r.data["payment_methods"]}
            self.assertEqual(methods["KPAY"]["total_paid"],"3501.00")
            self.assertEqual(methods["CASH"]["total_paid"],"0.00")
            self.assertEqual(methods["BANK"]["total_paid"],"0.00")
            self.assertEqual(SupplierPaymentBatch.objects.count(),1)
            self.assertEqual(SupplierPayment.objects.count(),4)
            self.assertEqual(SupplierOpeningBalanceEntry.objects.count(),2)

    def test_payable_dashboard_permission_dates_and_tenant_scope(self):
        from .payable_dashboard import SupplierPayableDashboard
        with tenant_context(self.tenants[0]):
            self.order()
            self.assertEqual(self.request(SupplierPayableDashboard,role="cashier").status_code,403)
            self.assertEqual(self.request(SupplierPayableDashboard,data={"start":"2020-02-01","end":"2020-01-01"}).status_code,400)
            self.assertEqual(self.request(SupplierPayableDashboard,data={"start":"2020-01-01","end":"2022-01-01"}).status_code,400)
            future=(self.today+timedelta(days=1)).isoformat()
            self.assertEqual(self.request(SupplierPayableDashboard,data={"end":future}).status_code,400)
            self.assertEqual(self.request(SupplierPayableDashboard).data["summary"]["total_due"],"10002.50")
            self.assertEqual(self.request(SupplierPayableDashboard,"post").status_code,405)
        with tenant_context(self.tenants[1]):
            r=self.request(SupplierPayableDashboard)
            self.assertEqual(r.status_code,200,r.data)
            self.assertEqual(r.data["summary"]["total_due"],"0.00")
            self.assertEqual(r.data["open_orders"],[])
            self.assertEqual(r.data["business_name"],"Shop b")

    def test_payable_dashboard_no_supplier_or_po_list_limit(self):
        from .payable_dashboard import SupplierPayableDashboard
        with tenant_context(self.tenants[0]):
            Supplier.objects.bulk_create([Supplier(pk=1000+i,name=f"Supplier {i}",email=f"new{i}@example.test") for i in range(101)])
            for _ in range(102):
                self.order()
            r=self.request(SupplierPayableDashboard)
            self.assertEqual(r.status_code,200,r.data)
            self.assertEqual(len(r.data["suppliers"]),103)
            self.assertEqual(len(r.data["open_orders"]),102)
            self.assertEqual(r.data["summary"]["po_due"],"1020255.00")
