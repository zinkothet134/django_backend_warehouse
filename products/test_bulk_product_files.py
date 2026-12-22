import csv
import io
import unittest
import uuid

from openpyxl import load_workbook
from inventory.bulk_files import FileProblem
from .bulk_product_files import HEADERS, MAX_ROWS, parse, template, generated_codes, price, reference, warnings, template_headers, MAX_DYNAMIC_ATTRIBUTES


def csv_bytes(rows, head=HEADERS):
    out = io.StringIO(newline='')
    w = csv.writer(out)
    w.writerow(head)
    w.writerows(rows)
    return out.getvalue().encode('utf-8-sig')


ROW = ['ဖိနပ်အသစ်', 'Demo', 'Sandals', '', '40', 'Black', 'Material=Rubber', '', '', '၅၀၀၀', '7,000', '8500']


class ProductFileTests(unittest.TestCase):
    def test_csv_unicode_and_prices(self):
        row = parse(csv_bytes([ROW]), 'new.csv')[0]
        self.assertEqual(row['product_name'], 'ဖိနပ်အသစ်')
        self.assertEqual(row['cost_price'], '5000.00')
        self.assertEqual(row['wholesale_price'], '7000.00')
        self.assertEqual(row['attributes'], [['Material','Rubber']])

    def test_excel_round_trip_and_text_codes(self):
        book = load_workbook(io.BytesIO(template('xlsx')))
        data = list(ROW); data[7] = '00042'; data[8] = '000080'
        book.active.append(data)
        out = io.BytesIO(); book.save(out); book.close()
        row = parse(out.getvalue(), 'new.xlsx')[0]
        self.assertEqual(row['sku'], '00042')
        self.assertEqual(row['barcode'], '000080')

    def test_numeric_codes_rejected(self):
        book = load_workbook(io.BytesIO(template('xlsx')))
        data = list(ROW); data[8] = 42
        book.active.append(data)
        out = io.BytesIO(); book.save(out); book.close()
        with self.assertRaisesRegex(FileProblem, 'stored as text'):
            parse(out.getvalue(), 'new.xlsx')

    def test_formula_rejected(self):
        book = load_workbook(io.BytesIO(template('xlsx')))
        data = list(ROW); data[11] = '=1+2'
        book.active.append(data)
        out = io.BytesIO(); book.save(out); book.close()
        with self.assertRaises(FileProblem):
            parse(out.getvalue(), 'new.xlsx')

    def test_price_validation(self):
        for bad in ('-1', '1.234', '100000000', '1e5', '=SUM(1)', '1,2,3', 'NaN', '0'):
            with self.subTest(bad=bad), self.assertRaises(FileProblem):
                price(bad, 'retail_price')
        self.assertEqual(price('0', 'cost_price'), '0.00')
        self.assertEqual(price('99,999,999.99', 'cost_price'), '99999999.99')

    def test_invalid_required_columns_and_row_limit(self):
        with self.assertRaises(FileProblem):
            parse(csv_bytes([['demo']], ['product_name']), 'new.csv')
        with self.assertRaises(FileProblem):
            parse(csv_bytes([ROW] * (MAX_ROWS + 1)), 'new.csv')

    def test_attribute_syntax_and_text_validation(self):
        for attr in ('Material', 'Material=Rubber;material=Plastic', 'Material='):
            data = list(ROW); data[6] = attr
            with self.subTest(attr=attr), self.assertRaises(FileProblem):
                parse(csv_bytes([data]), 'new.csv')
        data = list(ROW); data[0] = '=1+1'
        with self.assertRaises(FileProblem):
            parse(csv_bytes([data]), 'new.csv')

    def test_codes_stable_distinct_and_bounded(self):
        batch = uuid.uuid4()
        rows = parse(csv_bytes([ROW, ROW]), 'new.csv')
        first = generated_codes(rows[0], batch)
        self.assertEqual(first, generated_codes(rows[0], batch))
        self.assertNotEqual(first, generated_codes(rows[1], batch))
        self.assertNotEqual(first, generated_codes(rows[0], uuid.uuid4()))
        self.assertLessEqual(len(first[0]), 50)
        self.assertLessEqual(len(first[1]), 100)

    def test_warnings_and_reference(self):
        row = parse(csv_bytes([ROW]), 'new.csv')[0]
        self.assertEqual(warnings(row), [])
        row['wholesale_price'] = '10.00'
        self.assertIn('Wholesale price below cost', warnings(row))
        self.assertEqual(reference(' abc-1 '), 'ABC-1')
        with self.assertRaises(FileProblem):
            reference('')

    def test_invalid_file_and_blank_template(self):
        for raw, name in [(template('csv'), 'empty.csv'), (b'not excel','new.xlsx'),
                          (b'x'*2100000,'new.csv'), (b'y','new.xls')]:
            with self.subTest(name=name), self.assertRaises(FileProblem):
                parse(raw, name)


    def test_dynamic_csv_for_tenant_shoe(self):
        headers = template_headers(['Shoe'])
        self.assertEqual(headers, ('product_name', 'brand', 'category', 'description',
                                  'Shoe', 'sku', 'barcode', 'cost_price', 'wholesale_price', 'retail_price'))
        raw = template('csv', ['Shoe'])
        self.assertEqual(next(csv.reader(io.StringIO(raw.decode('utf-8-sig')))), list(headers))
        row = ['New sandals', 'Demo', 'Sandals', '', '12', '', '', '5000', '7000', '8500']
        result = parse(csv_bytes([row], headers), 'new.csv', ['Shoe'])[0]
        self.assertEqual(result['attributes'], [['Shoe', '12']])
        self.assertEqual(result['size'], '')
        self.assertEqual(result['color'], '')
        row[4] = ''
        self.assertEqual(parse(csv_bytes([row], headers), 'new.csv', ['Shoe'])[0]['attributes'], [])

    def test_dynamic_excel_wide_and_text_codes(self):
        names = ['Shoe', 'အရောင်'] + [f'Option {i}' for i in range(30)]
        headers = template_headers(names)
        book = load_workbook(io.BytesIO(template('xlsx', names)))
        self.assertEqual([c.value for c in book.active[1]], list(headers))
        from openpyxl.utils import get_column_letter
        for name in ['Shoe', 'sku', 'barcode', 'Option 29']:
            col = get_column_letter(headers.index(name) + 1)
            self.assertEqual(book.active.column_dimensions[col].number_format, '@')
        cells = {'product_name': 'Wide', 'brand': 'Demo', 'category': 'Sandals',
                 'Shoe': '012', 'အရောင်': 'နီ', 'Option 29': 'A',
                 'sku': '00042', 'barcode': '000080',
                 'cost_price': '5000', 'wholesale_price': '7000', 'retail_price': '8500'}
        book.active.append([cells.get(h, '') for h in headers])
        out = io.BytesIO(); book.save(out); book.close()
        row = parse(out.getvalue(), 'new.xlsx', names)[0]
        self.assertEqual(row['attributes'], [['Shoe','012'], ['အရောင်','နီ'], ['Option 29','A']])
        self.assertEqual(row['sku'], '00042')
        self.assertEqual(row['barcode'], '000080')

    def test_reserved_and_formula_like_headers(self):
        names = ['Size', 'Color', 'Brand', 'Attribute: Brand', '=1+2', 'Shoe Size', 'Shoe-Size']
        headers = template_headers(names)
        self.assertIn('Attribute: Size', headers)
        self.assertIn('Attribute: Color', headers)
        self.assertIn('Attribute: Brand', headers)
        self.assertIn('Attribute: Attribute: Brand', headers)
        self.assertIn('Attribute: =1+2', headers)
        self.assertIn('Shoe Size', headers)
        self.assertIn('Shoe-Size', headers)
        book = load_workbook(io.BytesIO(template('xlsx', names)))
        self.assertTrue(all(c.data_type == 's' for c in book.active[1]))
        book.close()
        data = {h: 'A' for h in headers[4:-5]}
        data.update(product_name='New', brand='Demo', category='Sandals',
                    cost_price='5000', wholesale_price='7000', retail_price='8500')
        result = parse(csv_bytes([[data.get(h, '') for h in headers]], headers), 'new.csv', names)[0]
        self.assertEqual(result['brand'], 'Demo')
        self.assertEqual(result['attributes'], [[n,'A'] for n in names])

    def test_dynamic_header_rejections(self):
        headers = list(template_headers(['Shoe']))
        row = ['New', 'Demo', 'Sandals', '', '12', '', '', '5000', '7000', '8500']
        with self.assertRaisesRegex(FileProblem, 'Unknown column'):
            parse(csv_bytes([row], headers), 'new.csv', ['Width'])
        with self.assertRaisesRegex(FileProblem, 'unique headers'):
            parse(csv_bytes([row+['12']], headers+['shoe']), 'new.csv', ['Shoe'])
        with self.assertRaisesRegex(FileProblem, 'more than once'):
            parse(csv_bytes([row+['shoe=12']], headers+['attributes']), 'new.csv', ['Shoe'])
        for value in ('=1+2', '@SUM(A1)'):
            bad = list(row); bad[4] = value
            with self.assertRaises(FileProblem):
                parse(csv_bytes([bad], headers), 'new.csv', ['Shoe'])
        with self.assertRaisesRegex(FileProblem, 'ambiguous'):
            template('csv', ['Shoe', ' shoe '])
        with self.assertRaisesRegex(FileProblem, 'at most'):
            template('xlsx', [f'Option {i}' for i in range(MAX_DYNAMIC_ATTRIBUTES+1)])

    def test_legacy_and_no_attribute_templates(self):
        row = parse(csv_bytes([ROW]), 'new.csv', ['Shoe','Size','Color','Material'])[0]
        self.assertEqual(row['attributes'], [['Material','Rubber']])
        self.assertEqual(row['size'], '40')
        headers = template_headers([])
        self.assertNotIn('attributes', headers)
        self.assertNotIn('size', headers)
        row = ['New', 'Demo', 'Sandals', '', '', '', '5000', '7000', '8500']
        self.assertEqual(parse(csv_bytes([row], headers), 'new.csv', [])[0]['attributes'], [])
