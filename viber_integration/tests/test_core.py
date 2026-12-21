import json
import unittest
from io import BytesIO
from unittest.mock import patch, MagicMock
from urllib.error import URLError
from PIL import Image
from viber_integration.client import parse_config, ConfigurationError, ViberError, call_viber, account_info
from viber_integration.catalog import make_preview
from viber_integration.photos import prepare_photo, PhotoError, MAX_JPEG, MAX_UPLOAD


def configured(**extra):
    config={'token':'test-only-a','origin':'https://a.example.test',**extra}
    return parse_config(json.dumps({'a':config}),'a')


class ConfigTests(unittest.TestCase):
    def test_tenant_configs_are_isolated(self):
        raw=json.dumps({'a':{'token':'fake-a','origin':'https://a.example.test'},'b':{'token':'fake-b','origin':'https://b.example.test'}})
        a,b=parse_config(raw,'a'),parse_config(raw,'b')
        self.assertNotEqual(a.webhook_key,b.webhook_key)
        self.assertNotEqual(a.fingerprint,b.fingerprint)
        with self.assertRaises(ConfigurationError):parse_config(raw,'public')
        with self.assertRaises(ConfigurationError):parse_config(raw,'other')

    def test_duplicates_and_invalid_origins(self):
        raw=json.dumps({'a':{'token':'same','origin':'https://a.example.test'},'b':{'token':'same','origin':'https://b.example.test'}})
        with self.assertRaises(ConfigurationError):parse_config(raw,'a')
        for origin in ['http://a.test','https://a.test/api','https://user:pass@a.test','https://a.test?secret=1','https://a.test:444']:
            with self.assertRaises(ConfigurationError):configured(origin=origin)

    @patch('viber_integration.client.build_opener')
    def test_provider_payload_and_api_acceptance(self, opener):
        response=MagicMock();response.__enter__.return_value.read.return_value=b'{"status":0,"message_token":123}'
        opener.return_value.open.return_value=response
        out=call_viber(configured(),'post',{'type':'picture','media':'https://a.example.test/photo.jpeg','from':'sender','text':'Example'})
        request=opener.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url,'https://chatapi.viber.com/pa/post')
        self.assertEqual(json.loads(request.data)['auth_token'],'test-only-a')
        self.assertEqual(out['message_token'],123)
        self.assertEqual(opener.return_value.open.call_count,1)

    @patch('viber_integration.client.build_opener')
    def test_api_rejection_and_uncertainty(self, opener):
        response=MagicMock();response.__enter__.return_value.read.return_value=b'{"status":12,"status_message":"do not expose this"}'
        opener.return_value.open.return_value=response
        with self.assertRaises(ViberError) as error:call_viber(configured(),'post')
        self.assertFalse(error.exception.uncertain)
        self.assertNotIn('do not expose',str(error.exception))
        opener.return_value.open.side_effect=URLError('connection lost')
        with self.assertRaises(ViberError) as error:call_viber(configured(),'post')
        self.assertTrue(error.exception.uncertain)

    @patch('viber_integration.client.call_viber')
    def test_select_only_superadmin(self, call):
        call.return_value={'Id':'pa:fake','chat_hostname':'Fake Test','members':[{'role':'admin','id':'a'},{'role':'superadmin','id':'z'}]}
        self.assertEqual(account_info(configured())['sender_id'],'z')
        with self.assertRaises(ViberError):account_info(configured(sender_id='a'))

    @patch('viber_integration.client.call_viber')
    def test_accept_live_channel_response_with_name(self, call):
        call.return_value={'status':0,'status_message':'ok','id':'pa:fake','name':'Fake Test','icon':'',
                           'members':[{'role':'superadmin','id':'z'},{'role':'superadmin','id':'b'}]}
        self.assertEqual(account_info(configured()),
                         {'channel_id':'pa:fake','channel_name':'Fake Test','sender_id':'b'})
        self.assertEqual(account_info(configured(sender_id='z'))['sender_id'],'z')
        with self.assertRaises(ViberError):account_info(configured(sender_id='other'))

    @patch('viber_integration.client.call_viber')
    def test_alternate_name_still_requires_valid_identity_and_superadmin(self, call):
        valid={'id':'pa:fake','name':'Fake Test','members':[{'role':'superadmin','id':'z'}]}
        for invalid in ({'id':None},{'name':None},{'name':123},{'name':'x'*256},
                        {'members':[{'role':'admin','id':'z'}]}):
            with self.subTest(invalid=invalid):
                call.return_value={**valid,**invalid}
                with self.assertRaises(ViberError):account_info(configured())


class CatalogTests(unittest.TestCase):
    def test_preview_has_code_prices_and_bundle(self):
        rows=[{'id':1,'sku':'SKU1','attributes':[{'name':'Size','value':'39'}],'available':12,'wholesale_price':'6000.00'}]
        preview=make_preview(12,'Example',rows,5)
        self.assertTrue(preview['caption'].startswith('ကုန်ပစ္စည်းကုဒ်: P-12'))
        self.assertIn('30,000',preview['caption'])
        self.assertIn('SKU1 (39)',preview['caption'])
        changed=make_preview(12,'Example',[{**rows[0],'available':11}],5)
        self.assertNotEqual(preview['preview_version'],changed['preview_version'])

    def test_mixed_price_does_not_claim_a_fixed_bundle_price(self):
        rows=[{'id':1,'sku':'A','attributes':[],'available':10,'wholesale_price':'100'}, {'id':2,'sku':'B','attributes':[],'available':10,'wholesale_price':'200'}]
        self.assertNotIn('တစ်တွဲဈေး —',make_preview(12,'Example',rows,5)['caption'])


class PhotoTests(unittest.TestCase):
    def test_png_becomes_jpeg_and_keeps_aspect_ratio(self):
        f=BytesIO();Image.new('RGBA',(900,1600),(30,50,70,128)).save(f,'PNG');f.seek(0)
        data=prepare_photo(f)
        self.assertLessEqual(len(data),MAX_JPEG)
        with Image.open(BytesIO(data)) as image:
            self.assertEqual(image.format,'JPEG');self.assertEqual(image.size,(900,1600));self.assertEqual(image.mode,'RGB')

    def test_reject_invalid_oversize_and_animated(self):
        with self.assertRaises(PhotoError):prepare_photo(BytesIO(b'not an image'))
        f=BytesIO();f.size=MAX_UPLOAD+1
        with self.assertRaises(PhotoError):prepare_photo(f)
        g=BytesIO();Image.new('RGB',(4,4)).save(g,'GIF');g.seek(0)
        with self.assertRaises(PhotoError):prepare_photo(g)
