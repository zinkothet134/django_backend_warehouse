"""Disposable local PostgreSQL only; creates synthetic tenant schemas."""
from io import BytesIO
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django_tenants.utils import tenant_context
from rest_framework.test import APIClient
from openpyxl import load_workbook
from customers.models import Client, Domain
from products.models import Product, ProductVariant
from .models import Stock, WarehouseLocation, StockImportBatch, StockImportEvent

BASE = '/api/inventory/bulk-import/'


@override_settings(ALLOWED_HOSTS=['bulka.test', 'bulkb.test'])
class StockImportTests(TransactionTestCase):
    def setUp(self):
        cfg = connection.settings_dict
        if cfg.get('HOST') not in ('127.0.0.1', 'localhost', '::1', '') or cfg.get('NAME') != 'test_footwear_pos_dev':
            self.fail('Safety stop: use local disposable test_footwear_pos_dev only.')
        self.api = APIClient()
        connection.set_schema_to_public()
        self.a = Client.objects.create(schema_name='bulka_test', name='Synthetic A')
        self.b = Client.objects.create(schema_name='bulkb_test', name='Synthetic B')
        for tenant, host in [(self.a,'bulka.test'), (self.b,'bulkb.test')]:
            Domain.objects.create(domain=host, tenant=tenant, is_primary=True)
            with tenant_context(tenant):
                for name, role in [('testadmin','ADMIN'), ('teststaff','WAREHOUSE'), ('teststaff2','WAREHOUSE'), ('testcashier','CASHIER')]:
                    get_user_model().objects.create_user(username=name, email=name+'@example.test', password='Test-stock-only!', role=role)
                p = Product.objects.create(name='Test Sandals')
                v = ProductVariant.objects.create(product=p, sku='TEST-1', cost_price=4000, wholesale_price=6000, retail_price=7000)
                w = WarehouseLocation.objects.create(name='Main')
                Stock.objects.create(variant=v,location=w,quantity_on_hand=20)
                if tenant == self.a:
                    self.variant, self.location = v.pk, w.pk
        self.admin = self.login('bulka.test','testadmin')
        self.staff = self.login('bulka.test','teststaff')
        self.staff2 = self.login('bulka.test','teststaff2')
        self.cashier = self.login('bulka.test','testcashier')

    def tearDown(self):
        connection.set_schema_to_public()
        for tenant in (getattr(self,'a',None), getattr(self,'b',None)):
            if tenant:
                tenant.delete(force_drop=True)
        super().tearDown()

    def login(self, host, user):
        reply = self.api.post('/api/accounts/login/', {'username':user, 'password':'Test-stock-only!'}, format='json', HTTP_HOST=host)
        self.assertEqual(reply.status_code,200,reply.data)
        return {'HTTP_HOST':host,'HTTP_AUTHORIZATION':'Bearer '+reply.data['access']}

    def approve(self, ref, mode):
        selection = {'location_id':self.location,'variant_ids':[self.variant]}
        review = self.api.post(BASE+'review/',selection,format='json',**self.admin)
        self.assertEqual(review.status_code,200,review.data)
        payload = {**selection,'reference':ref,'mode':mode,'review_version':review.data['review_version'],'confirmed':True}
        result = self.api.post(BASE+'batches/',payload,format='json',**self.admin)
        self.assertEqual(result.status_code,201,result.data)
        self.assertEqual(self.api.post(BASE+'batches/',payload,format='json',**self.admin).status_code,409)
        return BASE+'batches/'+result.data['id']+'/'

    def upload(self,path,ref,qty,kind='csv'):
        if kind == 'xlsx':
            response = self.api.get(path+'template/?kind=xlsx',**self.staff)
            self.assertEqual(response.status_code,200)
            wb = load_workbook(BytesIO(response.content))
            wb.active['G2'] = qty
            out = BytesIO(); wb.save(out); wb.close(); raw = out.getvalue()
        else:
            raw = f'batch_reference,sku,quantity\n{ref},TEST-1,{qty}\n'.encode()
        return self.api.post(path+'upload/',{'file':SimpleUploadedFile('stock.'+kind,raw)},format='multipart',**self.staff)

    def stock(self):
        with tenant_context(self.a):
            return Stock.objects.get(variant_id=self.variant,location_id=self.location).quantity_on_hand

    def test_receipt_approval_preview_idempotence_and_permissions(self):
        self.assertEqual(self.api.get(BASE+'batches/',**self.cashier).status_code,403)
        self.assertEqual(self.api.post(BASE+'review/',{},format='json',**self.staff).status_code,403)
        path = self.approve('GRN-1','RECEIVE')
        detail = self.api.get(path,**self.staff)
        self.assertNotIn('cost_price',detail.data['approved_rows'][0])
        other = self.login('bulkb.test','testadmin')
        self.assertEqual(self.api.get(path,**other).status_code,404)
        self.assertIn(self.api.get(path,**{**self.staff,'HTTP_HOST':'bulkb.test'}).status_code,(401,403))
        self.assertEqual(self.upload(path,'WRONG',5).status_code,400)
        result = self.upload(path,'GRN-1',5)
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(self.stock(),20)
        self.assertEqual(result.data['preview_rows'][0]['after'],25)
        payload = {'preview_version':str(result.data['preview_version']),'confirmed':True}
        self.assertEqual(self.api.post(path+'post/',payload,format='json',**self.staff2).status_code,403)
        posted = self.api.post(path+'post/',payload,format='json',**self.staff)
        self.assertEqual(posted.status_code,200,posted.data)
        self.assertEqual(self.stock(),25)
        self.assertEqual(self.api.post(path+'post/',payload,format='json',**self.staff).status_code,200)
        self.assertEqual(self.stock(),25)
        with tenant_context(self.a):
            self.assertEqual(StockImportEvent.objects.filter(action='POSTED').count(),1)
        with tenant_context(self.b):
            self.assertFalse(StockImportBatch.objects.exists())

    def test_physical_count_stale_preview_and_price_change(self):
        path = self.approve('COUNT-1','COUNT')
        result = self.upload(path,'COUNT-1',12,'xlsx')
        self.assertEqual(result.status_code,200,result.data)
        payload = {'preview_version':str(result.data['preview_version']),'confirmed':True}
        self.assertEqual(self.api.post(path+'post/',payload,format='json',**self.staff).status_code,403)
        with tenant_context(self.a):
            Stock.objects.filter(variant_id=self.variant,location_id=self.location).update(quantity_on_hand=19)
        self.assertEqual(self.api.post(path+'post/',payload,format='json',**self.admin).status_code,409)
        self.assertEqual(self.stock(),19)
        result = self.upload(path,'COUNT-1',11)
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(self.api.post(path+'post/',payload,format='json',**self.admin).status_code,409)
        payload['preview_version'] = str(result.data['preview_version'])
        posted = self.api.post(path+'post/',payload,format='json',**self.admin)
        self.assertEqual(posted.status_code,200,posted.data)
        self.assertEqual(self.stock(),11)
        path = self.approve('GRN-2','RECEIVE')
        with tenant_context(self.a):
            ProductVariant.objects.filter(pk=self.variant).update(wholesale_price=8000)
        self.assertEqual(self.upload(path,'GRN-2',4).status_code,409)
        self.assertEqual(self.stock(),11)
        cancelled = self.api.post(path+'cancel/',{'confirmed':True,'reason':'Price changed'},format='json',**self.admin)
        self.assertEqual(cancelled.status_code,200,cancelled.data)
        self.assertEqual(cancelled.data['status'],'CANCELLED')


    def test_inline_price_edit_admin_only_tenant_scoped_and_stale_approval(self):
        path = self.approve('PRICE-OLD', 'RECEIVE')
        selection = {'location_id':self.location, 'variant_ids':[self.variant]}
        review = self.api.post(BASE+'review/',selection,format='json',**self.admin)
        self.assertEqual(review.status_code,200,review.data)
        editor = BASE+f'catalog/{self.variant}/prices/'
        original = {'cost_price':'4000.00','wholesale_price':'6000.00','retail_price':'7000.00'}
        corrected = {'cost_price':'4200.00','wholesale_price':'6500.00','retail_price':'7500.00'}
        payload = {'expected_sku':'TEST-1','expected_prices':original,
                   'prices':corrected,'confirmed':True}
        for auth in (self.staff,self.cashier):
            self.assertEqual(self.api.post(editor,payload,format='json',**auth).status_code,403)
        crossed = {**self.admin,'HTTP_HOST':'bulkb.test'}
        self.assertIn(self.api.post(editor,payload,format='json',**crossed).status_code,(401,403))
        for invalid_payload in (
            {**payload,'confirmed':False},
            {**payload,'prices':{**corrected,'cost_price':'-1'}},
            {**payload,'prices':{**corrected,'retail_price':'100000000'}},
            {**payload,'prices':{**corrected,'wholesale_price':'6.123'}},
            {**payload,'prices':{**corrected,'wholesale_price':'1e4'}},
            {**payload,'prices':{**corrected,'retail_price':True}},
            {**payload,'prices':{**corrected,'sku':'INJECTED'}},
        ):
            self.assertEqual(self.api.post(editor,invalid_payload,format='json',**self.admin).status_code,400)
        with tenant_context(self.a):
            variant = ProductVariant.objects.get(pk=self.variant)
            self.assertEqual(str(variant.cost_price),'4000.00')
        result = self.api.post(editor,payload,format='json',**self.admin)
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual({k:result.data[k] for k in corrected},corrected)
        self.assertEqual(self.stock(),20)
        self.assertEqual(self.api.post(editor,payload,format='json',**self.admin).status_code,409)
        self.assertEqual(self.api.post(editor,{**payload,'expected_sku':'WRONG','expected_prices':corrected},
                                       format='json',**self.admin).status_code,409)
        stale = {**selection,'reference':'STALE-PRICE','mode':'RECEIVE',
                 'review_version':review.data['review_version'],'confirmed':True}
        self.assertEqual(self.api.post(BASE+'batches/',stale,format='json',**self.admin).status_code,409)
        # Old approved batch remains immutable and cannot import against stale prices.
        self.assertEqual(self.upload(path,'PRICE-OLD',5).status_code,409)
        self.assertEqual(self.stock(),20)
        detail = self.api.get(path,**self.admin)
        self.assertEqual(detail.data['approved_rows'][0]['wholesale_price'],'6000.00')
        fresh = self.api.post(BASE+'review/',selection,format='json',**self.admin)
        self.assertEqual(fresh.data['rows'][0]['wholesale_price'],'6500.00')
        self.approve('PRICE-NEW','RECEIVE')
        with tenant_context(self.b):
            self.assertEqual(str(ProductVariant.objects.get(sku='TEST-1').wholesale_price),'6000.00')
            self.assertEqual(Stock.objects.get(variant__sku='TEST-1').quantity_on_hand,20)

    def test_inline_price_edit_zero_and_inactive_sku(self):
        editor = BASE+f'catalog/{self.variant}/prices/'
        original = {'cost_price':'4000.00','wholesale_price':'6000.00','retail_price':'7000.00'}
        payload = {'expected_sku':'TEST-1','expected_prices':original,
                   'prices':{**original,'retail_price':'0'},'confirmed':True}
        result = self.api.post(editor,payload,format='json',**self.admin)
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(result.data['retail_price'],'0.00')
        with tenant_context(self.a):
            ProductVariant.objects.filter(pk=self.variant).update(is_active=False)
        self.assertEqual(self.api.post(editor,payload,format='json',**self.admin).status_code,409)
        self.assertEqual(self.stock(),20)
