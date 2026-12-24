"""Tenant integration tests; run only with disposable local PostgreSQL."""
import csv
import io
from decimal import Decimal
from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django_tenants.utils import tenant_context
from openpyxl import load_workbook
from rest_framework.test import APIClient

from customers.models import Client, Domain
from inventory.models import Stock, WarehouseLocation
from sales.models import Order, OrderItem, OrderPayment
from sales.printing import snapshot
from sales.vouchers import return_info
from sales.returns_centre import sold_item_name
from .models import Brand, Category, Product, ProductVariant, ProductPhoto, ProductNameUpdateBatch

BASE = '/api/products/name-update/'


@override_settings(ALLOWED_HOSTS=['names-a.test', 'names-b.test'])
class ProductNameUpdateTests(TransactionTestCase):
    def setUp(self):
        cfg = connection.settings_dict
        if cfg.get('HOST') not in ('127.0.0.1', 'localhost', '::1', '') or cfg.get('NAME') != 'test_footwear_pos_dev':
            self.fail('Safety stop: use disposable local test_footwear_pos_dev only.')
        connection.set_schema_to_public()
        self.a = Client.objects.create(schema_name='names_a_test', name='Synthetic A')
        self.b = Client.objects.create(schema_name='names_b_test', name='Synthetic B')
        self.api = APIClient()
        for tenant, host in ((self.a, 'names-a.test'), (self.b, 'names-b.test')):
            Domain.objects.create(domain=host, tenant=tenant, is_primary=True)
            with tenant_context(tenant):
                for user, role in [('admin','ADMIN'), ('warehouse','WAREHOUSE'), ('cashier','CASHIER')]:
                    get_user_model().objects.create_user(username=user, email=user+'@example.test',
                                                         password='Name-update-test-only!', role=role)
                brand = Brand.objects.create(name='India')
                category = Category.objects.create(name='Footwear')
                p = Product.objects.create(name='Original', brand=brand, category=category, description='Keep this')
                other = Product.objects.create(name='Other', brand=brand, category=category)
                Product.objects.create(name='Archived', brand=brand, category=category, is_active=False)
                v = ProductVariant.objects.create(product=p, sku='SKU-001', barcode='BAR-001',
                                                  cost_price=4000, wholesale_price=6000, retail_price=8000)
                w = WarehouseLocation.objects.create(name='Main')
                stock = Stock.objects.create(variant=v, location=w, quantity_on_hand=52)
                ProductPhoto.objects.create(product=p, image_jpeg=b'original-photo', thumbnail_jpeg=b'original-thumb')
                order = Order.objects.create(total_amount=16000, amount_paid=16000,
                                             payment_status='PAID', payment_method='CASH')
                OrderPayment.objects.create(order=order, amount=16000, payment_method='CASH', source='CHECKOUT')
                line = OrderItem.objects.create(order=order, variant=v, deducted_stock=stock, quantity=2,
                                                price_at_sale=8000, cost_at_sale=4000)
                if tenant == self.a:
                    self.pid, self.other_id, self.vid, self.stock_id = p.pk, other.pk, v.pk, stock.pk
                    self.order_id, self.line_id = order.pk, line.pk
        self.admin = self.login('names-a.test', 'admin')
        self.other_admin = self.login('names-b.test', 'admin')
        self.warehouse = self.login('names-a.test', 'warehouse')
        self.cashier = self.login('names-a.test', 'cashier')

    def tearDown(self):
        connection.set_schema_to_public()
        for tenant in (getattr(self, 'a', None), getattr(self, 'b', None)):
            if tenant:
                tenant.delete(force_drop=True)
        super().tearDown()

    def login(self, host, user):
        r = self.api.post('/api/accounts/login/', {'username': user, 'password': 'Name-update-test-only!'},
                          format='json', HTTP_HOST=host)
        self.assertEqual(r.status_code, 200, r.data)
        return {'HTTP_HOST': host, 'HTTP_AUTHORIZATION': 'Bearer '+r.data['access']}

    def template(self, kind='csv', auth=None):
        r = self.api.get(BASE+'template/', {'kind':kind}, **(auth or self.admin))
        self.assertEqual(r.status_code, 200, getattr(r, 'data', None))
        return r.content

    def filled(self, names, kind='csv', auth=None):
        raw = self.template(kind, auth)
        if kind == 'csv':
            rows = list(csv.reader(io.StringIO(raw.decode('utf-8-sig'))))
            for row in rows[1:]:
                row[4] = names.get(row[0], '')
            out = io.StringIO(newline=''); csv.writer(out).writerows(rows)
            return out.getvalue().encode('utf-8-sig')
        wb = load_workbook(io.BytesIO(raw))
        for row in wb.active.iter_rows(min_row=2):
            row[4].value = names.get(row[0].value, '')
        out = io.BytesIO(); wb.save(out); wb.close()
        return out.getvalue()

    def preview(self, raw, kind='csv', auth=None):
        return self.api.post(BASE+'batches/', {'file':SimpleUploadedFile('names.'+kind, raw)},
                             format='multipart', **(auth or self.admin))

    def approve(self, batch, auth=None):
        return self.api.post(BASE+'batches/'+batch['id']+'/approve/',
                             {'confirmed':True, 'review_version':batch['review_version']},
                             format='json', **(auth or self.admin))

    def test_excel_rename_preserves_stock_sku_prices_photo_order_and_receipt(self):
        order_url = f'/api/sales/orders/{self.order_id}/'
        before = self.api.get(order_url, **self.admin)
        self.assertEqual(before.status_code, 200, before.data)
        self.assertEqual(before.data['items'][0]['product_name'], 'Original')
        with tenant_context(self.a):
            v_before = ProductVariant.objects.filter(pk=self.vid).values().get()
            stock_before = Stock.objects.filter(pk=self.stock_id).values().get()
            photo_before = ProductPhoto.objects.filter(product_id=self.pid).values().get()
            receipt_before = snapshot(Order.objects.get(pk=self.order_id), include_customer_balance=False)['items']
            # Even a row inserted by older application code before rollout is covered.
            OrderItem.objects.filter(pk=self.line_id).update(product_name_at_sale=None)
        raw = self.filled({f'P-{self.pid}':'အမည်အသစ်'}, 'xlsx')
        review = self.preview(raw, 'xlsx')
        self.assertEqual(review.status_code, 201, review.data)
        self.assertEqual(review.data['changed_count'], 1)
        with tenant_context(self.a):
            self.assertEqual(Product.objects.get(pk=self.pid).name, 'Original')
        self.assertEqual(self.approve(review.data,self.warehouse).status_code,403)
        self.assertEqual(self.approve(review.data,self.other_admin).status_code,404)
        result = self.approve(review.data)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data['status'], 'APPLIED')
        self.assertEqual(self.approve(review.data).status_code,200)
        after = self.api.get(order_url, **self.admin)
        self.assertEqual(after.data, before.data)
        with tenant_context(self.a):
            p = Product.objects.get(pk=self.pid)
            self.assertEqual(p.name, 'အမည်အသစ်')
            self.assertEqual(p.description, 'Keep this')
            self.assertEqual(ProductVariant.objects.filter(pk=self.vid).values().get(), v_before)
            self.assertEqual(Stock.objects.filter(pk=self.stock_id).values().get(), stock_before)
            self.assertEqual(ProductPhoto.objects.filter(product_id=self.pid).values().get(), photo_before)
            line = OrderItem.objects.select_related('variant__product').get(pk=self.line_id)
            self.assertEqual(line.product_name_at_sale, 'Original')
            self.assertEqual(sold_item_name(line), 'Original · SKU-001')
            self.assertEqual(return_info(SimpleNamespace(order_item=line, quantity=1, reason='DEFECTIVE', disposition='QUARANTINE'))['name'], 'Original')
            self.assertEqual(snapshot(Order.objects.get(pk=self.order_id),include_customer_balance=False)['items'],receipt_before)
            self.assertEqual(OrderPayment.objects.get(order_id=self.order_id).amount, Decimal('16000.00'))
        with tenant_context(self.b):
            self.assertEqual(Product.objects.get(pk=self.pid).name, 'Original')
        new_order = self.api.post('/api/sales/orders/', {'order_type':'RETAIL','payment_method':'CASH',
                                  'items':[{'variant':self.vid,'quantity':1}]}, format='json', **self.admin)
        self.assertEqual(new_order.status_code, 201, new_order.data)
        self.assertEqual(new_order.data['items'][0]['product_name'], 'အမည်အသစ်')
        # Rename again; both original sales keep their own saved names.
        next_review = self.preview(self.filled({f'P-{self.pid}':'Latest name'}))
        self.assertEqual(next_review.status_code,201,next_review.data)
        self.assertEqual(self.approve(next_review.data).status_code,200)
        self.assertEqual(self.api.get(order_url,**self.admin).data['items'][0]['product_name'],'Original')
        self.assertEqual(self.api.get(f"/api/sales/orders/{new_order.data['id']}/",**self.admin).data['items'][0]['product_name'],'အမည်အသစ်')

    def test_migration_freezes_legacy_name(self):
        with tenant_context(self.a):
            OrderItem.objects.filter(pk=self.line_id).update(product_name_at_sale=None)
            migration = import_module('sales.migrations.0015_orderitem_product_name_snapshot')
            migration.freeze_current_names(apps, SimpleNamespace(connection=connection))
            self.assertEqual(OrderItem.objects.get(pk=self.line_id).product_name_at_sale,'Original')

    def test_permission_cross_tenant_template_and_tampering(self):
        for auth in (self.warehouse,self.cashier):
            self.assertEqual(self.api.get(BASE+'template/',**auth).status_code,403)
            self.assertEqual(self.api.get(BASE+'batches/',**auth).status_code,403)
        raw = self.filled({f'P-{self.pid}':'New'})
        # The synthetic shops deliberately have the same original names and IDs.
        self.assertEqual(self.preview(raw,auth=self.other_admin).status_code,400)
        rows = list(csv.reader(io.StringIO(raw.decode('utf-8-sig'))))
        rows[1][3] = 'tampered old name'
        out = io.StringIO(); csv.writer(out).writerows(rows)
        self.assertEqual(self.preview(out.getvalue().encode()).status_code,400)
        with tenant_context(self.a):
            self.assertFalse(ProductNameUpdateBatch.objects.exists())

    def test_duplicate_archived_names_stale_previews_and_cancel(self):
        for target in ('Other','Archived'):
            self.assertEqual(self.preview(self.filled({f'P-{self.pid}':target})).status_code,400)
        # Renaming both rows, then changing one out of band must reject all changes.
        review = self.preview(self.filled({f'P-{self.pid}':'New one',f'P-{self.other_id}':'New two'}))
        self.assertEqual(review.status_code,201,review.data)
        with tenant_context(self.a):
            Product.objects.filter(pk=self.other_id).update(name='Concurrent change')
        self.assertEqual(self.approve(review.data).status_code,409)
        with tenant_context(self.a):
            self.assertEqual(Product.objects.get(pk=self.pid).name,'Original')
        cancel = self.api.post(BASE+'batches/'+review.data['id']+'/cancel/',{'confirmed':True},format='json',**self.admin)
        self.assertEqual(cancel.status_code,200,cancel.data)
        self.assertEqual(self.approve(review.data).status_code,409)

    def test_complete_product_export_beyond_first_page(self):
        with tenant_context(self.a):
            Product.objects.bulk_create([Product(name=f'Extra {i}') for i in range(127)])
        for kind in ('csv','xlsx'):
            raw = self.template(kind)
            if kind == 'csv':
                rows = list(csv.reader(io.StringIO(raw.decode('utf-8-sig'))))
                self.assertEqual(len(rows),130)
            else:
                wb = load_workbook(io.BytesIO(raw))
                self.assertEqual(wb.active.max_row,130); wb.close()
        response = self.api.get(BASE+'template/',{'kind':'csv','search':f'P-{self.pid}'},**self.admin)
        self.assertEqual(response.status_code,200)
        self.assertEqual(len(list(csv.reader(io.StringIO(response.content.decode('utf-8-sig'))))),2)
