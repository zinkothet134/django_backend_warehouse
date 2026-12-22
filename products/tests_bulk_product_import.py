"""Local disposable PostgreSQL only. No production DB or Viber calls."""
import csv
from io import BytesIO, StringIO
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django_tenants.utils import tenant_context
from rest_framework.test import APIClient
from openpyxl import load_workbook
from customers.models import Client, Domain
from inventory.models import Stock
from .models import Brand, Category, Attribute, AttributeValue, Product, ProductVariant, ProductImportBatch
from .test_bulk_product_files import csv_bytes
from .bulk_product_files import template

BASE = '/api/products/bulk-create/'
ROW = ['New sandals', 'Demo', 'Sandals', 'Same description', '40', 'Black', '', '', '', '5000', '7000', '8500']


@override_settings(ALLOWED_HOSTS=['proda.test', 'prodb.test'])
class ProductImportTests(TransactionTestCase):
    def setUp(self):
        cfg = connection.settings_dict
        if cfg.get('HOST') not in ('127.0.0.1','localhost','::1','') or cfg.get('NAME') != 'test_footwear_pos_dev':
            self.fail('Safety stop: only local disposable test_footwear_pos_dev.')
        connection.set_schema_to_public()
        self.a = Client.objects.create(schema_name='proda_test', name='Synthetic A')
        self.b = Client.objects.create(schema_name='prodb_test', name='Synthetic B')
        for tenant, host in [(self.a,'proda.test'),(self.b,'prodb.test')]:
            Domain.objects.create(domain=host, tenant=tenant, is_primary=True)
            with tenant_context(tenant):
                for name, role in [('testadmin','ADMIN'),('teststaff','WAREHOUSE'),('teststaff2','WAREHOUSE'),('testcashier','CASHIER')]:
                    get_user_model().objects.create_user(username=name,email=name+'@example.test',password='Test-catalog-only!',role=role)
                brand = Brand.objects.create(name='Demo')
                category = Category.objects.create(name='Sandals')
                color = Attribute.objects.create(name='Color')
                size = Attribute.objects.create(name='Size')
                AttributeValue.objects.create(attribute=color,value='Black')
                AttributeValue.objects.create(attribute=color,value='Blue')
                AttributeValue.objects.create(attribute=size,value='40')
                p = Product.objects.create(name='Existing',brand=brand,category=category)
                ProductVariant.objects.create(product=p,sku='EXISTING',barcode='BAR-EXISTING',cost_price=1,wholesale_price=2,retail_price=3)
        self.api = APIClient()
        self.admin = self.login('proda.test','testadmin')
        self.staff = self.login('proda.test','teststaff')
        self.other_staff = self.login('proda.test','teststaff2')
        self.cashier = self.login('proda.test','testcashier')

    def tearDown(self):
        connection.set_schema_to_public()
        for tenant in (getattr(self,'a',None),getattr(self,'b',None)):
            if tenant:
                tenant.delete(force_drop=True)
        super().tearDown()

    def login(self, host, username):
        response = self.api.post('/api/accounts/login/', {'username':username,'password':'Test-catalog-only!'}, format='json',HTTP_HOST=host)
        self.assertEqual(response.status_code,200)
        return {'HTTP_HOST':host,'HTTP_AUTHORIZATION':'Bearer '+response.data['access']}

    def submit(self, ref, rows, auth=None, xlsx=False):
        name, raw = 'products.csv', csv_bytes(rows)
        if xlsx:
            # Explicitly keep testing old-format Excel uploads after templates
            # become dynamic. The new endpoint is tested separately below.
            wb = load_workbook(BytesIO(template('xlsx')))
            for row in rows:
                wb.active.append(row)
            out = BytesIO(); wb.save(out); wb.close()
            name, raw = 'products.xlsx', out.getvalue()
        return self.api.post(BASE+'batches/',{'reference':ref,'file':SimpleUploadedFile(name,raw)},format='multipart',**(auth or self.staff))

    def test_grouped_excel_creation_admin_permissions_and_idempotence(self):
        second = list(ROW); second[5] = 'Blue'
        r = self.submit('NEW-1',[ROW,second],xlsx=True)
        self.assertEqual(r.status_code,201,r.data)
        self.assertEqual(r.data['product_count'],1)
        self.assertEqual(r.data['row_count'],2)
        self.assertNotIn('cost_price',r.data['rows'][0])
        path = BASE+'batches/'+r.data['id']+'/'
        self.assertEqual(self.api.get(path,**self.other_staff).status_code,404)
        self.assertEqual(self.api.get(BASE+'batches/',**self.cashier).status_code,403)
        b_auth = self.login('prodb.test','testadmin')
        self.assertEqual(self.api.get(path,**b_auth).status_code,404)
        self.assertIn(self.api.get(path,**{**self.admin,'HTTP_HOST':'prodb.test'}).status_code,(401,403))
        admin_review = self.api.get(path,**self.admin)
        self.assertEqual(admin_review.data['rows'][0]['cost_price'],'5000.00')
        payload = {'confirmed':True,'review_version':r.data['review_version']}
        self.assertEqual(self.api.post(path+'approve/',payload,format='json',**self.staff).status_code,403)
        with tenant_context(self.a):
            self.assertEqual(Product.objects.count(),1)
            self.assertEqual(ProductVariant.objects.count(),1)
        result = self.api.post(path+'approve/',payload,format='json',**self.admin)
        self.assertEqual(result.status_code,200,result.data)
        self.assertEqual(result.data['status'],'CREATED')
        self.assertEqual(self.api.post(path+'approve/',payload,format='json',**self.admin).status_code,200)
        with tenant_context(self.a):
            self.assertEqual(Product.objects.count(),2)
            self.assertEqual(ProductVariant.objects.count(),3)
            self.assertFalse(Stock.objects.exists())
            p = Product.objects.get(name='New sandals')
            self.assertEqual(p.variants.count(),2)
            for v in p.variants.all():
                self.assertEqual(v.attribute_values.count(),2)
                self.assertIsNotNone(v.barcode)
        with tenant_context(self.b):
            self.assertEqual(Product.objects.count(),1)
            self.assertFalse(ProductImportBatch.objects.exists())

    def test_invalid_duplicates_and_stale_preview(self):
        bad = list(ROW); bad[1] = 'Missing'
        self.assertEqual(self.submit('BAD',[bad]).status_code,400)
        self.assertEqual(self.submit('DUP',[ROW,ROW]).status_code,400)
        bad = list(ROW); bad[7] = 'BAR-EXISTING'
        self.assertEqual(self.submit('CODE',[bad]).status_code,400)
        bad = list(ROW); bad[0] = 'existing'
        self.assertEqual(self.submit('NAME',[bad]).status_code,400)
        r = self.submit('STALE',[ROW])
        self.assertEqual(r.status_code,201,r.data)
        self.assertEqual(self.submit('STALE',[ROW]).status_code,409)
        path = BASE+'batches/'+r.data['id']+'/'
        with tenant_context(self.a):
            Brand.objects.filter(name='Demo').update(name='Changed')
        self.assertEqual(self.api.post(path+'approve/',{'confirmed':True,'review_version':r.data['review_version']},format='json',**self.admin).status_code,409)
        self.assertEqual(self.api.post(path+'cancel/',{'confirmed':True,'reason':'Changed catalog'},format='json',**self.admin).status_code,200)
        with tenant_context(self.a):
            self.assertEqual(Product.objects.count(),1)
            self.assertFalse(Stock.objects.exists())

    def test_csv_creation_and_duplicate_detected_at_approval(self):
        first = self.submit('CSV-1',[ROW])
        second = self.submit('CSV-2',[ROW])
        self.assertEqual(first.status_code,201,first.data)
        self.assertEqual(second.status_code,201,second.data)
        for response, expected in [(first,200),(second,409)]:
            path = BASE+'batches/'+response.data['id']+'/approve/'
            payload = {'confirmed':True,'review_version':response.data['review_version']}
            result = self.api.post(path,payload,format='json',**self.admin)
            self.assertEqual(result.status_code,expected,result.data)
        with tenant_context(self.a):
            self.assertEqual(Product.objects.count(),2)
            self.assertEqual(ProductVariant.objects.count(),2)
            self.assertFalse(Stock.objects.exists())
            self.assertEqual(ProductImportBatch.objects.filter(status='CREATED').count(),1)


    def test_dynamic_templates_are_tenant_specific_and_approve(self):
        with tenant_context(self.a):
            shoe = Attribute.objects.create(name='Shoe')
            AttributeValue.objects.create(attribute=shoe, value='12')
        with tenant_context(self.b):
            width = Attribute.objects.create(name='Width')
            AttributeValue.objects.create(attribute=width, value='Wide')
        auth_b = self.login('prodb.test','testadmin')
        a_options = self.api.get(BASE+'options/', **self.staff)
        b_options = self.api.get(BASE+'options/', **auth_b)
        self.assertEqual(a_options.status_code,200)
        self.assertEqual(b_options.status_code,200)
        self.assertIn({'name':'Shoe','column':'Shoe','values':['12']}, a_options.data['attributes'])
        self.assertNotIn('Width', [a['name'] for a in a_options.data['attributes']])
        self.assertIn({'name':'Width','column':'Width','values':['Wide']}, b_options.data['attributes'])
        self.assertNotIn('Shoe', [a['name'] for a in b_options.data['attributes']])

        def get_headers(auth, kind):
            t = self.api.get(BASE+f'template/?kind={kind}', **auth)
            self.assertEqual(t.status_code,200)
            self.assertEqual(t['Cache-Control'],'private, no-store')
            if kind == 'csv':
                return next(csv.reader(StringIO(t.content.decode('utf-8-sig'))))
            wb = load_workbook(BytesIO(t.content))
            headers = [c.value for c in wb.active[1]]; wb.close()
            return headers

        headers = get_headers(self.staff, 'csv')
        self.assertEqual(headers, get_headers(self.staff, 'xlsx'))
        other_headers = get_headers(auth_b, 'csv')
        self.assertEqual(other_headers, get_headers(auth_b, 'xlsx'))
        self.assertIn('Shoe', headers)
        self.assertNotIn('Width', headers)
        self.assertIn('Width', other_headers)
        self.assertNotIn('Shoe', other_headers)
        self.assertIn('Attribute: Size', headers)
        self.assertNotIn('attributes', headers)

        cells = {'product_name':'Dynamic sandals','brand':'Demo','category':'Sandals',
                 'Shoe':'12','Attribute: Color':'Black','cost_price':'5000',
                 'wholesale_price':'7000','retail_price':'8500'}
        data = [cells.get(h,'') for h in headers]
        def upload(raw, name, ref, auth):
            return self.api.post(BASE+'batches/', {'reference':ref,'file':SimpleUploadedFile(name,raw)},
                                 format='multipart', **auth)
        raw = csv_bytes([data], headers)
        self.assertEqual(upload(raw,'new.csv','WRONG-TENANT',auth_b).status_code,400)
        bad = list(data); bad[headers.index('Shoe')] = '99'
        self.assertEqual(upload(csv_bytes([bad], headers),'new.csv','BAD-VALUE',self.staff).status_code,400)
        pending = upload(raw,'new.csv','DYNAMIC-CSV',self.staff)
        self.assertEqual(pending.status_code,201,pending.data)
        # Both formats resolve the same attributes, prices and creation workflow.
        t = self.api.get(BASE+'template/?kind=xlsx', **self.staff)
        wb = load_workbook(BytesIO(t.content))
        wb.active.append(data)
        out = BytesIO(); wb.save(out); wb.close()
        pending_xlsx = upload(out.getvalue(),'new.xlsx','DYNAMIC-XLSX',self.staff)
        self.assertEqual(pending_xlsx.status_code,201,pending_xlsx.data)
        self.assertEqual(pending.data['rows'][0]['attributes'],pending_xlsx.data['rows'][0]['attributes'])
        path = BASE+'batches/'+pending.data['id']+'/approve/'
        reviewed = self.api.post(path,{'confirmed':True,'review_version':pending.data['review_version']},
                                 format='json', **self.admin)
        self.assertEqual(reviewed.status_code,200,reviewed.data)
        with tenant_context(self.a):
            variant = Product.objects.get(name='Dynamic sandals').variants.get()
            self.assertEqual(set(variant.attribute_values.values_list('attribute__name','value')),
                             {('Shoe','12'),('Color','Black')})
            self.assertFalse(Stock.objects.exists())
        with tenant_context(self.b):
            self.assertFalse(Product.objects.filter(name='Dynamic sandals').exists())
            self.assertFalse(ProductImportBatch.objects.exists())
