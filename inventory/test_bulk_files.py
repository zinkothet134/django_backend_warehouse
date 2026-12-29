"""Pure parser tests; can run even without Django or a database."""
import io
import csv as csv_module
import unittest
from openpyxl import load_workbook
from .bulk_files import MAX_ROWS, STOCK_MAX_FILE, FileProblem, build_template, match_rows, read_table, stock_after

APPROVED = [
    {'id': 1, 'sku': 'IND-FOO-က', 'product': 'ဖိနပ်', 'variant': 'Size: 40', 'wholesale_price': '8500.00'},
    {'id': 2, 'sku': '00042', 'product': 'Top Sun', 'variant': 'Standard', 'wholesale_price': '12000.00'},
]


def parse(raw, name='stock.csv', mode='RECEIVE'):
    return match_rows(read_table(raw, name), APPROVED, 'GRN-1', 'Main', mode)


def csv(rows):
    return ('batch_reference,sku,quantity\n' + rows).encode('utf-8-sig')


class BulkFileTests(unittest.TestCase):
    def test_utf8_csv_and_myanmar_quantity(self):
        self.assertEqual(parse(csv('GRN-1,IND-FOO-က,၆\nGRN-1,00042,12\n')),
                         [{'variant_id': 1, 'quantity': 6}, {'variant_id': 2, 'quantity': 12}])

    def test_xlsx_round_trip(self):
        raw = build_template('GRN-1', 'Main', APPROVED, 'xlsx')
        wb = load_workbook(io.BytesIO(raw))
        ws = wb.active
        self.assertEqual(ws['B3'].value, '00042')
        ws['G2'] = 4
        ws['G3'] = 7
        out = io.BytesIO(); wb.save(out); wb.close()
        self.assertEqual(parse(out.getvalue(), 'stock.xlsx'), [{'variant_id':1,'quantity':4}, {'variant_id':2,'quantity':7}])

    def test_reject_duplicate_or_missing_skus(self):
        for rows in ('GRN-1,IND-FOO-က,6\nGRN-1,IND-FOO-က,12\n', 'GRN-1,00042,12\n',
                     'GRN-1,IND-FOO-က,6\nGRN-1,UNKNOWN,12\n'):
            with self.subTest(rows=rows), self.assertRaises(FileProblem):
                parse(csv(rows))

    def test_reject_wrong_reference(self):
        with self.assertRaises(FileProblem):
            parse(csv('GRN-2,IND-FOO-က,6\nGRN-1,00042,12\n'))

    def test_reject_price_edits(self):
        raw = ('batch_reference,sku,wholesale_price,quantity\nGRN-1,IND-FOO-က,9999,6\nGRN-1,00042,12000,12\n').encode()
        with self.assertRaises(FileProblem):
            parse(raw)

    def test_zero_only_for_count(self):
        raw = csv('GRN-1,IND-FOO-က,0\nGRN-1,00042,12\n')
        with self.assertRaises(FileProblem):
            parse(raw)
        self.assertEqual(parse(raw,mode='COUNT')[0]['quantity'],0)

    def test_invalid_quantities(self):
        for q in ('-1', '1.5', '', '1000001', 'NaN', '=3+5', '1e3'):
            with self.subTest(q=q), self.assertRaises(FileProblem):
                parse(csv(f'GRN-1,IND-FOO-က,{q}\nGRN-1,00042,12\n'))

    def test_formula_cells_rejected(self):
        wb = load_workbook(io.BytesIO(build_template('GRN-1', 'Main', APPROVED, 'xlsx')))
        wb.active['G2'] = '=1+1'; wb.active['G3'] = 2
        out=io.BytesIO(); wb.save(out); wb.close()
        with self.assertRaises(FileProblem):
            parse(out.getvalue(), 'formula.xlsx')

    def test_limits_and_invalid_files(self):
        for raw,name in [(b'x'*(STOCK_MAX_FILE+1), 'file.csv'), (b'not excel','file.xlsx'), (b'wrong','file.xls'),
                         (b'sku,quantity\nA,2\n','file.csv')]:
            with self.subTest(name=name), self.assertRaises(FileProblem):
                read_table(raw,name)

    def test_stock_math(self):
        self.assertEqual(stock_after(10, 6, 'RECEIVE'), 16)
        self.assertEqual(stock_after(10, 6, 'COUNT'), 6)
        self.assertEqual(stock_after(10, 0, 'COUNT'), 0)
        with self.assertRaises(FileProblem):
            stock_after(2147483647, 1, 'RECEIVE')

    def test_csv_template_formula_safe(self):
        inputs = [{**APPROVED[0], 'sku': '=not-a-formula', 'product': '+Example'}]
        out = build_template('GRN-1', 'Main', inputs, 'csv').decode('utf-8-sig')
        self.assertIn("'=not-a-formula", out)
        self.assertIn("'+Example", out)

    def test_full_size_excel_and_csv_round_trip(self):
        approved = [{**APPROVED[0], 'id': i, 'sku': f'ALL-{i:05d}'} for i in range(1, MAX_ROWS+1)]
        for kind in ('xlsx', 'csv'):
            with self.subTest(kind=kind):
                raw = build_template('GRN-1', 'Main', approved, kind)
                self.assertLessEqual(len(raw), STOCK_MAX_FILE)
                if kind == 'xlsx':
                    wb = load_workbook(io.BytesIO(raw))
                    self.assertEqual(wb.active.max_row, MAX_ROWS+1)
                    for row in range(2, MAX_ROWS+2):
                        wb.active.cell(row, 7, 1)
                    out = io.BytesIO()
                    wb.save(out); wb.close()
                    filled = out.getvalue()
                else:
                    rows = list(csv_module.reader(io.StringIO(raw.decode('utf-8-sig'))))
                    self.assertEqual(len(rows), MAX_ROWS+1)
                    for row in rows[1:]:
                        row[-1] = '1'
                    out = io.StringIO(newline='')
                    csv_module.writer(out).writerows(rows)
                    filled = out.getvalue().encode('utf-8-sig')
                records = read_table(filled, 'stock.' + kind)
                self.assertEqual(len(records), MAX_ROWS)
                expected = [{'variant_id': i, 'quantity': 1} for i in range(1, MAX_ROWS+1)]
                self.assertEqual(match_rows(records, approved, 'GRN-1', 'Main', 'RECEIVE'), expected)
                with self.assertRaises(FileProblem):
                    match_rows(records[:-1], approved, 'GRN-1', 'Main', 'RECEIVE')

    def test_over_limit_rejected_both_formats(self):
        raw = csv(''.join(f'GRN-1,SKU-{i},1\n' for i in range(MAX_ROWS+1)))
        with self.assertRaises(FileProblem):
            read_table(raw, 'oversize.csv')
        approved = [{**APPROVED[0], 'id': i, 'sku': f'ALL-{i}'} for i in range(MAX_ROWS+1)]
        with self.assertRaises(FileProblem):
            read_table(build_template('GRN-1', 'Main', approved, 'xlsx'), 'oversize.xlsx')

    def test_bundle_column_is_optional_exact_and_legacy_safe(self):
        approved = [{**r, 'online_wholesale_pack_size': 4} for r in APPROVED]
        for size in ('0', '3', '၄', '5', '6', '7', '8', '9', '10', ''):
            raw = ('batch_reference,sku,quantity,online_wholesale_pack_size\n'
                   f'GRN-1,IND-FOO-က,13,{size}\nGRN-1,00042,12,\n').encode()
            result = match_rows(read_table(raw, 'stock.csv'), approved, 'GRN-1', 'Main', 'RECEIVE')
            self.assertEqual(result[0]['quantity'], 13)  # Never multiply pair quantities.
            expected = int(size) if size else 4
            if expected != 4:
                self.assertEqual((result[0]['pack_before'], result[0]['pack_after']), (4, expected))
            else:
                self.assertNotIn('pack_after', result[0])
            self.assertNotIn('pack_after', result[1])
        for size in ('1','2','11','-3','3.5','TRUE','=3+1','1e1'):
            raw = ('batch_reference,sku,quantity,online_wholesale_pack_size\n'
                   f'GRN-1,IND-FOO-က,13,{size}\nGRN-1,00042,12,\n').encode()
            with self.subTest(size=size), self.assertRaises(FileProblem):
                match_rows(read_table(raw, 'stock.csv'), approved, 'GRN-1', 'Main', 'RECEIVE')
        with self.assertRaises(FileProblem):
            parse(b'batch_reference,sku,quantity,online_wholesale_pack_size\nGRN-1,IND-FOO-\xe1\x80\x80,5,3\nGRN-1,00042,5,\n')

    def test_new_excel_and_csv_templates_include_existing_pack_sizes(self):
        approved = [{**r, 'online_wholesale_pack_size': n} for r,n in zip(APPROVED, (3,10))]
        for kind in ('xlsx','csv'):
            raw = build_template('GRN-1','Main',approved,kind)
            if kind == 'xlsx':
                book = load_workbook(io.BytesIO(raw))
                self.assertEqual(book.active['H1'].value,'online_wholesale_pack_size')
                self.assertEqual(book.active['H3'].value,'10')
                self.assertEqual(book.active.data_validations.dataValidation[0].formula1, '"0,3,4,5,6,7,8,9,10"')
                book.active['G2'] = 5
                book.active['G3'] = 9
                book.active['H2'] = 7
                out = io.BytesIO()
                book.save(out); book.close(); data = out.getvalue()
            else:
                table = list(csv_module.reader(io.StringIO(raw.decode('utf-8-sig'))))
                self.assertEqual(table[0][-1],'online_wholesale_pack_size')
                self.assertEqual(table[2][-1],'10')
                table[1][6:8] = ['5','7']
                table[2][6] = '9'
                out = io.StringIO(newline='')
                csv_module.writer(out).writerows(table)
                data = out.getvalue().encode()
            self.assertEqual(match_rows(read_table(data,'stock.'+kind),approved,'GRN-1','Main','RECEIVE'),[
                {'variant_id':1,'quantity':5,'pack_before':3,'pack_after':7},
                {'variant_id':2,'quantity':9},
            ])
