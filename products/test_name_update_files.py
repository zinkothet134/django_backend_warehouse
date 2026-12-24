"""Pure file tests; no Django or PostgreSQL required."""
import csv
import io
import unittest
from openpyxl import load_workbook, Workbook
from inventory.bulk_files import FileProblem
from .name_update_files import HEADERS, MAX_ROWS, MAX_FILE, build_template, parse

ROW = dict(product_code='P-15', brand='India', category='Footwear', current_name='ဖိနပ်ဟောင်း',
           new_name='ဖိနပ်အသစ်', verification='a'*64)


class ProductNameFileTests(unittest.TestCase):
    def test_excel_and_csv_round_trip(self):
        for kind in ('xlsx', 'csv'):
            with self.subTest(kind=kind):
                raw = build_template([ROW], kind)
                row = parse(raw, 'names.' + kind)[0]
                self.assertEqual({h: row[h] for h in HEADERS}, ROW)
                self.assertEqual(row['product_id'], 15)
                self.assertEqual(row['row_number'], 2)

    def test_blank_names_are_allowed_for_unchanged_rows(self):
        for kind in ('xlsx', 'csv'):
            row = parse(build_template([{**ROW, 'new_name': ''}], kind), 'names.' + kind)[0]
            self.assertEqual(row['new_name'], '')

    def test_csv_escapes_old_formula_text_excel_is_literal(self):
        source = {**ROW, 'current_name': '=OLD', 'brand': '+Brand'}
        excel = build_template([source], 'xlsx')
        wb = load_workbook(io.BytesIO(excel))
        self.assertEqual(wb.active['D2'].value, '=OLD')
        self.assertEqual(wb.active['D2'].data_type, 's')
        wb.close()
        out = parse(build_template([source], 'csv'), 'names.csv')[0]
        self.assertEqual(out['current_name'], "'=OLD")
        self.assertEqual(out['brand'], "'+Brand")

    def test_formula_cells_and_dangerous_names_rejected(self):
        raw = build_template([ROW], 'xlsx')
        wb = load_workbook(io.BytesIO(raw))
        wb.active['E2'] = '=1+1'
        out = io.BytesIO(); wb.save(out); wb.close()
        with self.assertRaises(FileProblem):
            parse(out.getvalue(), 'names.xlsx')
        for value in ('=1+1', '+test', '-test', '@test', 'x\nY', 'x'*256):
            with self.subTest(value=value), self.assertRaises(FileProblem):
                parse(build_template([{**ROW, 'new_name': value}], 'xlsx'), 'names.xlsx')

    def test_bad_identity_and_duplicate_rows(self):
        for rows in ([{**ROW, 'product_code': '15'}], [{**ROW, 'verification': 'wrong'}], [ROW, ROW]):
            with self.subTest(rows=rows), self.assertRaises(FileProblem):
                parse(build_template(rows, 'csv'), 'names.csv')

    def test_extra_columns_and_numeric_cells_rejected(self):
        wb = Workbook(); ws = wb.active
        ws.append(HEADERS + ('price',))
        ws.append([ROW[h] for h in HEADERS] + ['2000'])
        out = io.BytesIO(); wb.save(out); wb.close()
        with self.assertRaises(FileProblem):
            parse(out.getvalue(), 'names.xlsx')
        wb = load_workbook(io.BytesIO(build_template([ROW], 'xlsx')))
        wb.active['E2'] = 123
        out = io.BytesIO(); wb.save(out); wb.close()
        with self.assertRaises(FileProblem):
            parse(out.getvalue(), 'names.xlsx')

    def test_full_catalog_and_overflow(self):
        rows = [{**ROW, 'product_code': f'P-{i+1}'} for i in range(MAX_ROWS)]
        for kind in ('xlsx', 'csv'):
            self.assertEqual(len(parse(build_template(rows, kind), 'names.' + kind)), MAX_ROWS)
        with self.assertRaises(FileProblem):
            build_template(rows + [ROW], 'csv')
        out = io.StringIO(newline='')
        writer = csv.writer(out); writer.writerow(HEADERS)
        writer.writerows([[f'P-{i+1}', *[ROW[k] for k in HEADERS[1:]]] for i in range(MAX_ROWS+1)])
        with self.assertRaises(FileProblem):
            parse(out.getvalue().encode(), 'names.csv')

    def test_invalid_file_and_headers(self):
        for raw, filename in [(b'not excel', 'bad.xlsx'), (b'x'*(MAX_FILE+1), 'bad.csv'),
                              (b'product_code,new_name\nP-1,New\n','bad.csv'),
                              (b'binary', 'bad.xls'), (b'\xff', 'bad.csv')]:
            with self.subTest(filename=filename), self.assertRaises(FileProblem):
                parse(raw, filename)
