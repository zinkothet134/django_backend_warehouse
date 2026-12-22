import unittest
from viber_integration.order_parser import parse_message, parse_line
from viber_integration.assistant_quote import make_quote


class ParserTests(unittest.TestCase):
    def test_burmese_bundle_no_assumed_pack(self):
        x=parse_line('P-၆၀ ၃ တွဲ လိုချင်ပါတယ်')
        self.assertEqual((x['codes'],x['quantity'],x['unit'],x['bundle_size']),(['P-60'],3,'bundles',None))
        self.assertIn('bundle_size_missing',x['warnings'])

    def test_explicit_bundle_and_multiple_lines(self):
        a,b=parse_message('P-60 တစ်တွဲ ၆ ရံ ၃ တွဲ\nTop Sun ၁၈ ရံ ပေးပါ')
        self.assertEqual((a['quantity'],a['bundle_size']),(3,6))
        self.assertEqual((b['search_hint'],b['quantity'],b['unit']),('Top Sun',18,'pairs'))

    def test_exact_sku_preserves_myanmar_digits(self):
        x=parse_line('IND-FOO-PI၃ ၆ ရံ')
        self.assertEqual(x['skus'],['IND-FOO-PI၃'])
        self.assertEqual(x['quantity'],6)

    def test_ambiguous_not_assigned(self):
        x=parse_line('P-60 3 တွဲ P-20 4 တွဲ')
        self.assertIsNone(x['quantity'])
        self.assertIn('multiple_references',x['warnings'])
        for x in ('P-60 2.5 ရံ','P-60 -3 ရံ','P-60 0 ရံ','P-60 9999999 ရံ','P-60 12345'):
            self.assertIsNone(parse_line(x)['quantity'])

    def test_message_limits(self):
        with self.assertRaises(ValueError):parse_message('x'*5001)
        with self.assertRaises(ValueError):parse_message('\n'.join(['x']*21))


class QuoteTests(unittest.TestCase):
    def row(self, **extra):
        return {'id':1,'product_id':60,'product_code':'P-60','product_name':'Top Sun','sku':'TS-1','attributes':[],
                'wholesale_price':'8500.00','total_available':52,'checkout_available':52,'quantity':18,**extra}

    def test_price_and_customer_reply(self):
        quote=make_quote([self.row()])
        self.assertTrue(quote['ready']); self.assertEqual(quote['total'],'153000.00')
        self.assertIn('153,000',quote['reply']); self.assertIn('P-60',quote['reply'])
        self.assertNotEqual(quote['quote_version'],make_quote([self.row(wholesale_price='9000.00')])['quote_version'])
        self.assertNotEqual(quote['quote_version'],make_quote([self.row(checkout_available=51)])['quote_version'])

    def test_stock_across_locations_not_checkoutable(self):
        quote=make_quote([self.row(total_available=52,checkout_available=10)])
        self.assertFalse(quote['ready']);self.assertEqual(quote['reply'],'')
        self.assertEqual(quote['issues'][0]['code'],'insufficient_single_location')

    def test_missing_price_and_order_total_limit(self):
        self.assertFalse(make_quote([self.row(wholesale_price='0.00')])['ready'])
        self.assertFalse(make_quote([self.row(wholesale_price='99999999.99')])['ready'])
