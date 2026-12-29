"""Disposable local PostgreSQL only; creates synthetic tenant schemas."""
from io import BytesIO
import csv
from io import StringIO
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
from .bulk_files import MAX_ROWS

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

    def test_all_catalog_pages_approval_templates_and_post(self):
        # More than both the old search limit and the former 500-SKU batch limit.
        with tenant_context(self.a):
            p = Product.objects.get(name='Test Sandals')
            ProductVariant.objects.bulk_create([
                ProductVariant(product=p, sku=f'ALL-{i:04d}', cost_price=4000,
                               wholesale_price=6000, retail_price=7000)
                for i in range(500)
            ])
            ProductVariant.objects.create(product=p, sku='ALL-INACTIVE', cost_price=4000,
                                          wholesale_price=6000, retail_price=7000, is_active=False)
        legacy = self.api.get(BASE+'catalog/', **self.admin)
        self.assertEqual(len(legacy.data), 100)
        pages = []
        for page in range(1, 7):
            resp = self.api.get(BASE+'catalog/', {'page': page}, **self.admin)
            self.assertEqual(resp.status_code, 200, resp.data)
            self.assertEqual(resp.data['count'], 501)
            self.assertEqual(resp.data['page'], page)
            pages.extend(r['id'] for r in resp.data['results'])
        self.assertEqual(len(set(pages)), 501)
        self.assertEqual(self.api.get(BASE+'catalog/?page=0', **self.admin).status_code, 400)
        all_rows = self.api.get(BASE+'catalog/?all=1', **self.admin)
        self.assertEqual(all_rows.status_code, 200, all_rows.data)
        self.assertEqual(all_rows.data['count'], 501)
        self.assertEqual([r['id'] for r in all_rows.data['results']], pages)
        filtered = self.api.get(BASE+'catalog/?all=1&search=ALL-', **self.admin)
        self.assertEqual(filtered.data['count'], 500)
        self.assertEqual(self.api.get(BASE+'catalog/?all=1', **self.staff).status_code, 403)
        other = self.login('bulkb.test', 'testadmin')
        self.assertEqual(self.api.get(BASE+'catalog/?all=1', **other).data['count'], 1)
        payload = {'location_id': self.location, 'variant_ids': pages}
        review = self.api.post(BASE+'review/', payload, format='json', **self.admin)
        self.assertEqual(review.status_code, 200, review.data)
        self.assertEqual(len(review.data['rows']), 501)
        batch = self.api.post(BASE+'batches/', {**payload, 'reference': 'ALL-COUNT', 'mode': 'COUNT',
                              'review_version': review.data['review_version'], 'confirmed': True},
                              format='json', **self.admin)
        self.assertEqual(batch.status_code, 201, batch.data)
        self.assertEqual(batch.data['row_count'], 501)
        path = BASE+'batches/'+batch.data['id']+'/'
        response = self.api.get(path+'template/?kind=xlsx', **self.staff)
        self.assertEqual(response.status_code, 200)
        wb = load_workbook(BytesIO(response.content))
        self.assertEqual(wb.active.max_row, 502)
        self.assertEqual({row[1].value for row in wb.active.iter_rows(min_row=2)}, {r['sku'] for r in all_rows.data['results']})
        wb.close()
        response = self.api.get(path+'template/?kind=csv', **self.staff)
        self.assertEqual(response.status_code, 200)
        rows = list(csv.reader(StringIO(response.content.decode('utf-8-sig'))))
        self.assertEqual(len(rows), 502)
        for row in rows[1:]:
            row[rows[0].index('quantity')] = '3'
        out = StringIO(newline='')
        csv.writer(out).writerows(rows)
        uploaded = self.api.post(path+'upload/', {'file': SimpleUploadedFile('stock.csv', out.getvalue().encode('utf-8-sig'))},
                                 format='multipart', **self.staff)
        self.assertEqual(uploaded.status_code, 200, uploaded.data)
        self.assertEqual(len(uploaded.data['preview_rows']), 501)
        self.assertEqual(self.stock(), 20)
        confirmation = {'preview_version': str(uploaded.data['preview_version']), 'confirmed': True}
        posted = self.api.post(path+'post/', confirmation, format='json', **self.admin)
        self.assertEqual(posted.status_code, 200, posted.data)
        with tenant_context(self.a):
            self.assertEqual(Stock.objects.filter(location_id=self.location, quantity_on_hand=3).count(), 501)
        self.assertEqual(self.api.post(path+'post/', confirmation, format='json', **self.admin).status_code, 200)
        with tenant_context(self.b):
            self.assertEqual(Stock.objects.get(variant__sku='TEST-1').quantity_on_hand, 20)

    def test_all_catalog_over_limit_never_silently_truncates(self):
        with tenant_context(self.a):
            p = Product.objects.get(name='Test Sandals')
            ProductVariant.objects.bulk_create([
                ProductVariant(product=p, sku=f'OVER-{i:04d}', cost_price=4000,
                               wholesale_price=6000, retail_price=7000)
                for i in range(MAX_ROWS)
            ])
        response = self.api.get(BASE+'catalog/?all=1', **self.admin)
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn(str(MAX_ROWS), str(response.data))
        page = self.api.get(BASE+'catalog/?page=1', **self.admin)
        self.assertEqual(page.data['count'], MAX_ROWS+1)
        filtered = self.api.get(BASE+'catalog/?all=1&search=OVER-', **self.admin)
        self.assertEqual(filtered.status_code, 200, filtered.data)
        self.assertEqual(filtered.data['count'], MAX_ROWS)

    def test_bundle_edit_bulk_admin_only_all_or_nothing(self):
        path = self.approve('PACK-OLD', 'RECEIVE')
        with tenant_context(self.a):
            p = Product.objects.get(name='Test Sandals')
            second = ProductVariant.objects.create(product=p, sku='TEST-2', cost_price=4000,
                                                    wholesale_price=6000, retail_price=7000).pk
        rows = [{'id': self.variant, 'expected_sku':'TEST-1', 'expected_pack_size':0},
                {'id': second, 'expected_sku':'TEST-2', 'expected_pack_size':0}]
        url = BASE+'catalog/bundle-sizes/'
        payload = {'confirmed':True, 'pack_size':10, 'rows':rows}
        for auth in (self.staff,self.cashier):
            self.assertEqual(self.api.post(url,payload,format='json',**auth).status_code,403)
        for size in (1,2,11,3.5,'7',True):
            self.assertEqual(self.api.post(url,{**payload,'pack_size':size},format='json',**self.admin).status_code,400)
        stale = [rows[0],{**rows[1],'expected_pack_size':4}]
        self.assertEqual(self.api.post(url,{**payload,'rows':stale},format='json',**self.admin).status_code,409)
        with tenant_context(self.a):
            self.assertEqual(ProductVariant.objects.get(pk=self.variant).online_wholesale_pack_size,0)
        result = self.api.post(url,payload,format='json',**self.admin)
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(result.data['changed'],2)
        self.assertEqual({r['online_wholesale_pack_size'] for r in result.data['rows']},{10})
        self.assertEqual(self.stock(),20)
        self.assertEqual(self.api.post(url,payload,format='json',**self.admin).status_code,409)
        self.assertEqual(self.upload(path,'PACK-OLD',5).status_code,409)
        with tenant_context(self.a):
            v = ProductVariant.objects.get(pk=self.variant)
            self.assertEqual(str(v.wholesale_price),'6000.00')
        with tenant_context(self.b):
            self.assertEqual(ProductVariant.objects.get(sku='TEST-1').online_wholesale_pack_size,0)

    def test_stock_and_bundle_preview_requires_admin_and_posts_once(self):
        path = self.approve('PACK-RECEIVE','RECEIVE')
        raw = b'batch_reference,sku,quantity,online_wholesale_pack_size\nPACK-RECEIVE,TEST-1,13,7\n'
        def upload(auth):
            return self.api.post(path+'upload/',{'file':SimpleUploadedFile('stock.csv',raw)},
                                 format='multipart',**auth)
        self.assertEqual(upload(self.staff).status_code,403)
        staged = upload(self.admin)
        self.assertEqual(staged.status_code,200,staged.data)
        self.assertEqual(staged.data['preview_rows'][0]['pack_after'],7)
        self.assertEqual(staged.data['preview_rows'][0]['after'],33)
        self.assertEqual(self.stock(),20)
        with tenant_context(self.a):
            self.assertEqual(ProductVariant.objects.get(pk=self.variant).online_wholesale_pack_size,0)
        payload = {'preview_version':str(staged.data['preview_version']),'confirmed':True}
        self.assertEqual(self.api.post(path+'post/',payload,format='json',**self.staff).status_code,403)
        self.assertEqual(self.api.post(path+'post/',payload,format='json',**self.admin).status_code,200)
        self.assertEqual(self.api.post(path+'post/',payload,format='json',**self.admin).status_code,200)
        self.assertEqual(self.stock(),33)
        with tenant_context(self.a):
            v = ProductVariant.objects.get(pk=self.variant)
            self.assertEqual(v.online_wholesale_pack_size,7)
            self.assertEqual(str(v.wholesale_price),'6000.00')
            self.assertEqual(StockImportEvent.objects.get(action='POSTED').details['rows'][0]['pack_after'],7)

    def test_stale_pack_preview_never_updates_inventory_or_bundle(self):
        path = self.approve('PACK-STALE','RECEIVE')
        raw = b'batch_reference,sku,quantity,online_wholesale_pack_size\nPACK-STALE,TEST-1,6,9\n'
        staged = self.api.post(path+'upload/',{'file':SimpleUploadedFile('stock.csv',raw)},
                               format='multipart',**self.admin)
        self.assertEqual(staged.status_code,200,staged.data)
        with tenant_context(self.a):
            ProductVariant.objects.filter(pk=self.variant).update(online_wholesale_pack_size=8)
        result = self.api.post(path+'post/',{'preview_version':str(staged.data['preview_version']),
                               'confirmed':True},format='json',**self.admin)
        self.assertEqual(result.status_code,409)
        self.assertEqual(self.stock(),20)
        with tenant_context(self.a):
            self.assertEqual(ProductVariant.objects.get(pk=self.variant).online_wholesale_pack_size,8)

    def test_legacy_approval_still_supports_stock_only_upload(self):
        from .bulk_import import state
        path = self.approve('OLD-RECEIPT','RECEIVE')
        with tenant_context(self.a):
            b = StockImportBatch.objects.get(reference='OLD-RECEIPT')
            _, rows, version = state(self.location,[self.variant],legacy=True)
            b.approved_rows, b.approval_version = rows, version
            b.save(update_fields=['approved_rows','approval_version'])
        raw = b'batch_reference,sku,quantity,online_wholesale_pack_size\nOLD-RECEIPT,TEST-1,3,8\n'
        self.assertEqual(self.api.post(path+'upload/',{'file':SimpleUploadedFile('stock.csv',raw)},
                                      format='multipart',**self.admin).status_code,400)
        staged = self.upload(path,'OLD-RECEIPT',3)
        self.assertEqual(staged.status_code,200,staged.data)
        self.assertEqual(self.api.post(path+'post/',{'preview_version':str(staged.data['preview_version']),
                         'confirmed':True},format='json',**self.staff).status_code,200)
        self.assertEqual(self.stock(),23)
