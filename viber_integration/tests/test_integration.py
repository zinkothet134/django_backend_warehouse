"""Local disposable PostgreSQL integration tests; all Viber requests are mocked."""
import json
import os
import uuid
from io import BytesIO
from unittest.mock import patch
from PIL import Image
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django_tenants.utils import tenant_context
from rest_framework.test import APIClient
from customers.models import Client, Domain
from products.models import Product, ProductVariant
from inventory.models import WarehouseLocation, Stock
from viber_integration.models import ViberPost
from viber_integration.client import ViberError,parse_config


@override_settings(ALLOWED_HOSTS=['vibera.test','viberb.test'])
class ViberTenantTests(TransactionTestCase):
    def setUp(self):
        cfg=connection.settings_dict
        if cfg.get('HOST') not in ('127.0.0.1','localhost','::1','') or cfg.get('NAME')!='test_footwear_pos_dev':
            self.fail('Safety stop: use the local disposable test_footwear_pos_dev database.')
        connection.set_schema_to_public()
        self.a=Client.objects.create(schema_name='vibera_test',name='Synthetic A')
        self.b=Client.objects.create(schema_name='viberb_test',name='Synthetic B')
        for tenant,host in ((self.a,'vibera.test'),(self.b,'viberb.test')):
            Domain.objects.create(domain=host,tenant=tenant,is_primary=True)
            with tenant_context(tenant):
                get_user_model().objects.create_user(username='testadmin',email='admin@example.test',password='Test-viber-only!',role='ADMIN')
                get_user_model().objects.create_user(username='testcashier',email='cashier@example.test',password='Test-viber-only!',role='CASHIER')
                p=Product.objects.create(name='Test Sandals')
                v=ProductVariant.objects.create(product=p,sku='TEST-1',wholesale_price=6000,retail_price=7000)
                loc=WarehouseLocation.objects.create(name='Test stock')
                Stock.objects.create(variant=v,location=loc,quantity_on_hand=20)
                if tenant==self.a:self.product_id,self.variant_id=p.pk,v.pk
        self.env=patch.dict(os.environ,{'VIBER_CHANNELS_JSON':json.dumps({'vibera_test':{'token':'fake-a','origin':'https://vibera.test'},'viberb_test':{'token':'fake-b','origin':'https://viberb.test'}})})
        self.env.start();self.addCleanup(self.env.stop)
        self.client=APIClient()

    def tearDown(self):
        connection.set_schema_to_public()
        for tenant in (getattr(self,'a',None),getattr(self,'b',None)):
            if tenant: tenant.delete(force_drop=True)
        super().tearDown()

    def login(self,host,user='testadmin'):
        reply=self.client.post('/api/accounts/login/',{'username':user,'password':'Test-viber-only!'},format='json',HTTP_HOST=host)
        self.assertEqual(reply.status_code,200)
        return {'HTTP_HOST':host,'HTTP_AUTHORIZATION':'Bearer '+reply.data['access']}

    @patch('viber_integration.views.call_viber')
    @patch('viber_integration.views.account_info')
    def test_publish_idempotency_and_tenant_permissions(self, info, call):
        info.return_value={'channel_id':'pa:test','channel_name':'Mock Channel','sender_id':'mock-sender'}
        call.return_value={'status':0,'message_token':42}
        auth=self.login('vibera.test')
        self.assertIn(self.client.get('/api/viber/status/',**{**auth,'HTTP_HOST':'viberb.test'}).status_code,(401,403))
        cashier=self.login('vibera.test','testcashier')
        self.assertEqual(self.client.get('/api/viber/products/',**cashier).status_code,403)
        result=self.client.post('/api/viber/setup/',{'channel_id':'pa:test','confirmed':True},format='json',**auth)
        self.assertEqual(result.status_code,200)
        selection={'product_id':self.product_id,'variant_ids':[self.variant_id],'bundle_size':5}
        preview=self.client.post('/api/viber/preview/',selection,format='json',**auth)
        self.assertEqual(preview.status_code,200)
        request_id=str(uuid.uuid4())
        picture=BytesIO();Image.new('RGB',(30,50),'blue').save(picture,'JPEG');raw=picture.getvalue()
        def publish():
            return self.client.post('/api/viber/publish/',{**selection,'variant_ids':json.dumps(selection['variant_ids']),'request_id':request_id,'preview_version':preview.data['preview_version'],'caption':preview.data['caption'],'confirmed':'true','channel_id':'pa:test','image':SimpleUploadedFile('shoe.jpeg',raw,content_type='image/jpeg')},format='multipart',**auth)
        first=publish();self.assertEqual(first.status_code,201);self.assertEqual(first.data['state'],'SENT')
        second=publish();self.assertEqual(second.status_code,200)
        self.assertEqual(call.call_count,2)  # setup + one publish only
        with tenant_context(self.a):
            post=ViberPost.objects.get(pk=request_id)
            media_id=post.media_id
            self.assertEqual(Stock.objects.get(variant_id=self.variant_id).quantity_on_hand,20)
        b_auth=self.login('viberb.test')
        self.assertEqual(self.client.get(f'/api/viber/posts/{request_id}/',**b_auth).status_code,404)
        self.assertEqual(self.client.get(f'/api/viber/images/{media_id}.jpeg',HTTP_HOST='viberb.test').status_code,404)
        picture_result=self.client.get(f'/api/viber/images/{media_id}.jpeg',HTTP_HOST='vibera.test')
        self.assertEqual(picture_result.status_code,200)
        self.assertEqual(picture_result['Content-Type'],'image/jpeg')
        conf=parse_config(os.environ['VIBER_CHANNELS_JSON'],'vibera_test')
        callback={'event':'webhook','message_token':123}
        self.assertEqual(self.client.post(f'/api/viber/webhook/{conf.webhook_key}/',callback,format='json',HTTP_HOST='vibera.test').status_code,200)
        self.assertEqual(self.client.post(f'/api/viber/webhook/{conf.webhook_key}/',callback,format='json',HTTP_HOST='viberb.test').status_code,404)
        call.side_effect=ViberError('Connection lost.',uncertain=True)
        request_id=str(uuid.uuid4())
        uncertain=publish();self.assertEqual(uncertain.status_code,201);self.assertEqual(uncertain.data['state'],'UNKNOWN')
        retry=publish();self.assertEqual(retry.status_code,200);self.assertEqual(retry.data['state'],'UNKNOWN')
        self.assertEqual(call.call_count,3)  # the uncertain post was not submitted twice

    def test_order_assistant_quote_and_owner_scoped_draft(self):
        from sales.models import Order, CartDraft, OrderPayment
        auth=self.login('vibera.test','testcashier')
        base='/api/viber/assistant/'
        message=f'P-{self.product_id} ၃ တွဲ၊ တစ်တွဲ ၆ ရံ လိုချင်ပါတယ်'
        analyzed=self.client.post(base+'analyze/',{'message':message},format='json',**auth)
        self.assertEqual(analyzed.status_code,200)
        suggestion=analyzed.data['suggestions'][0]
        self.assertEqual((suggestion['quantity'],suggestion['bundle_size']),(3,6))
        self.assertEqual([x['id'] for x in suggestion['candidates']],[self.variant_id])
        self.assertNotIn('cost_price',suggestion['candidates'][0])
        catalog=self.client.get(base+'catalog/',{'search':'TEST-1'},**auth)
        self.assertEqual(catalog.status_code,200)
        self.assertEqual(catalog.data[0]['id'],self.variant_id)
        with tenant_context(self.a):
            first=Stock.objects.get(variant_id=self.variant_id)
            other=WarehouseLocation.objects.create(name='Other active location')
            Stock.objects.create(variant_id=self.variant_id,location=other,quantity_on_hand=5)
            orders_before=Order.objects.count(); payments_before=OrderPayment.objects.count()
        bad=self.client.post(base+'quote/',{'items':[{'variant':self.variant_id,'quantity':22}]},format='json',**auth)
        self.assertEqual(bad.status_code,200); self.assertFalse(bad.data['ready'])
        self.assertEqual((bad.data['lines'][0]['total_available'],bad.data['lines'][0]['checkout_available']),(25,20))
        items=[{'variant':self.variant_id,'quantity':18}]
        quote=self.client.post(base+'quote/',{'items':items},format='json',**auth)
        self.assertEqual(quote.status_code,200);self.assertTrue(quote.data['ready']);self.assertEqual(quote.data['total'],'108000.00')
        payload={'items':items,'quote_version':quote.data['quote_version'],'draft_id':str(uuid.uuid4()),'confirmed':True,'customer_name':'Synthetic customer'}
        with tenant_context(self.a):
            Stock.objects.filter(pk=first.pk).update(quantity_on_hand=19)
        stale=self.client.post(base+'drafts/',payload,format='json',**auth)
        self.assertEqual(stale.status_code,409)
        with tenant_context(self.a):
            self.assertEqual(CartDraft.objects.count(),0)
            Stock.objects.filter(pk=first.pk).update(quantity_on_hand=20)
        result=self.client.post(base+'drafts/',payload,format='json',**auth)
        self.assertEqual(result.status_code,201)
        self.assertEqual(result.data['snapshot']['order_type'],'WHOLESALE')
        self.assertEqual(result.data['snapshot']['items'][0]['quantity'],18)
        self.assertEqual(result.data['snapshot']['items'][0]['price_at_sale'],'6000.00')
        self.assertEqual(self.client.post(base+'drafts/',payload,format='json',**auth).status_code,409)
        path=base+'drafts/'+payload['draft_id']+'/'
        self.assertEqual(self.client.get(path,**auth).status_code,200)
        self.assertEqual(self.client.get('/api/sales/cart-drafts/',**auth).data[0]['id'],payload['draft_id'])
        a_admin=self.login('vibera.test')
        self.assertEqual(self.client.get(path,**a_admin).status_code,404)
        b_admin=self.login('viberb.test')
        self.assertEqual(self.client.get(path,**b_admin).status_code,404)
        self.assertIn(self.client.post(base+'quote/',{'items':items},format='json',**{**auth,'HTTP_HOST':'viberb.test'}).status_code,(401,403))
        with tenant_context(self.a):
            self.assertEqual(CartDraft.objects.count(),1)
            self.assertEqual(Order.objects.count(),orders_before)
            self.assertEqual(OrderPayment.objects.count(),payments_before)
            self.assertEqual(Stock.objects.get(pk=first.pk).quantity_on_hand,20)
        with tenant_context(self.b):
            self.assertFalse(CartDraft.objects.exists())

    def test_catalog_pagination_129_active_products_and_legacy_clients(self):
        with tenant_context(self.a):
            products = Product.objects.bulk_create([Product(name=f'PageTest {i:03d}') for i in range(129)])
            variants = ProductVariant.objects.bulk_create([
                ProductVariant(product=p, sku=f'PAGE-{i:03d}', wholesale_price=6000, retail_price=7000)
                for i, p in enumerate(products)
            ])
            archived = Product.objects.create(name='PageTest archived', is_active=False)
            ProductVariant.objects.create(product=archived, sku='PAGE-ARCHIVED', wholesale_price=1, retail_price=1)
        admin = self.login('vibera.test')
        cashier = self.login('vibera.test','testcashier')
        endpoints = [
            ('/api/products/variants/', admin, {v.pk for v in variants}),
            ('/api/products/catalog/', admin, {p.pk for p in products}),
            ('/api/viber/products/', admin, {p.pk for p in products}),
            ('/api/viber/assistant/catalog/', cashier, {v.pk for v in variants}),
        ]
        for endpoint, auth, expected in endpoints:
            with self.subTest(endpoint=endpoint):
                first = self.client.get(endpoint, {'search':'PageTest','page':1,'page_size':100}, **auth)
                second = self.client.get(endpoint, {'search':'PageTest','page':2,'page_size':100}, **auth)
                self.assertEqual(first.status_code, 200)
                self.assertEqual(second.status_code, 200)
                self.assertEqual(first.data['count'], 129)
                self.assertEqual(second.data['count'], 129)
                self.assertEqual(len(first.data['results']), 100)
                self.assertEqual(len(second.data['results']), 29)
                self.assertIsNotNone(first.data['next'])
                self.assertIsNone(second.data['next'])
                all_ids = [x['id'] for x in first.data['results'] + second.data['results']]
                self.assertEqual(set(all_ids), expected)
                self.assertEqual(len(all_ids), len(set(all_ids)))
        self.assertEqual(len(self.client.get('/api/viber/products/',{'search':'PageTest'},**admin).data),50)
        self.assertEqual(len(self.client.get('/api/viber/assistant/catalog/',{'search':'PageTest'},**cashier).data),60)
        self.assertEqual(self.client.get('/api/viber/products/',{'page':1},**cashier).status_code,403)
        other = self.login('viberb.test')
        response = self.client.get('/api/viber/products/',{'search':'PageTest','page':1,'page_size':100},**other)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.data['count'],0)

    def test_exchange_pagination_preserves_price_and_stock_eligibility(self):
        from decimal import Decimal
        from sales.models import Order, OrderItem, CustomerReturn
        with tenant_context(self.a):
            product = Product.objects.create(name='ExchangePageTest')
            loc = WarehouseLocation.objects.get(name='Test stock')
            variants = ProductVariant.objects.bulk_create([
                ProductVariant(product=product,sku=f'EX-PAGE-{i:03d}',wholesale_price=6000,retail_price=7000)
                for i in range(129)
            ])
            stocks = Stock.objects.bulk_create([Stock(variant=v,location=loc,quantity_on_hand=20) for v in variants])
            zero = ProductVariant.objects.create(product=product,sku='EX-PAGE-PRICE-ZERO',wholesale_price=0,retail_price=7000)
            Stock.objects.create(variant=zero,location=loc,quantity_on_hand=20)
            short = ProductVariant.objects.create(product=product,sku='EX-PAGE-SHORT',wholesale_price=6000,retail_price=7000)
            Stock.objects.create(variant=short,location=loc,quantity_on_hand=0)
            inactive = ProductVariant.objects.create(product=product,sku='EX-PAGE-INACTIVE',wholesale_price=6000,retail_price=7000,is_active=False)
            Stock.objects.create(variant=inactive,location=loc,quantity_on_hand=20)
            original = ProductVariant.objects.get(pk=self.variant_id)
            original.wholesale_price = 0
            original.save(update_fields=['wholesale_price'])
            order = Order.objects.create(order_type='WHOLESALE',total_amount=5500)
            item = OrderItem.objects.create(order=order,variant=original,quantity=1,price_at_sale=5500)
            returned = CustomerReturn.objects.create(order_item=item,request_id=uuid.uuid4(),quantity=1,reason='OTHER',disposition='RESTOCK',location=loc,received_by='testadmin')
            path = f'/api/sales/orders/{order.pk}/returns/{returned.pk}/exchange-options/'
        admin = self.login('vibera.test')
        legacy = self.client.get(path,{'search':'ExchangePageTest'},**admin)
        self.assertEqual(legacy.status_code,200)
        self.assertEqual(len(legacy.data['results']),40)
        self.assertTrue(legacy.data['more'])
        first = self.client.get(path,{'search':'ExchangePageTest','page':1,'page_size':100},**admin)
        second = self.client.get(path,{'search':'ExchangePageTest','page':2,'page_size':100},**admin)
        self.assertEqual(first.status_code,200)
        self.assertEqual(second.status_code,200)
        self.assertEqual(first.data['count'],129)
        self.assertEqual(len(first.data['results']),100)
        self.assertEqual(len(second.data['results']),29)
        results = first.data['results'] + second.data['results']
        self.assertEqual({s['stock_id'] for s in results},{s.pk for s in stocks})
        self.assertTrue(all(Decimal(s['unit_price']) == Decimal('6000') for s in results))
        same_sku = self.client.get(path,{'page':1},**admin)
        self.assertEqual(same_sku.data['count'],1)
        self.assertEqual(Decimal(same_sku.data['results'][0]['unit_price']),Decimal('5500'))
        cashier = self.login('vibera.test','testcashier')
        self.assertEqual(self.client.get(path,{'search':'ExchangePageTest','page':1},**cashier).status_code,403)
        with tenant_context(self.a):
            self.assertEqual(Order.objects.count(),1)
            self.assertEqual(Stock.objects.filter(pk__in=[s.pk for s in stocks],quantity_on_hand=20).count(),129)
