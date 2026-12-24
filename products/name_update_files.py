"""Bounded, formula-safe product-name update templates and parsing."""
import csv
import io
import re
import unicodedata
from pathlib import PurePosixPath

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from inventory.bulk_files import FileProblem, _xlsx_rows, safe_text

MAX_ROWS = 2000
MAX_FILE = 8 * 1024 * 1024
MAX_UNPACKED = 32 * 1024 * 1024
HEADERS = ('product_code', 'brand', 'category', 'current_name', 'new_name', 'verification')
CODE = re.compile(r'P-([1-9][0-9]{0,17})\Z', re.ASCII)


def literal(value):
    if value is None:
        return ''
    if not isinstance(value, str) or len(value) > 501:
        raise FileProblem('Use text cells, not numbers, dates or formulas.')
    return value


def new_name(value):
    value = unicodedata.normalize('NFC', literal(value).strip())
    if (len(value) > 255 or any(unicodedata.category(c) in ('Cc', 'Cs') for c in value)
            or value.startswith(('=', '+', '-', '@'))):
        raise FileProblem('New name must be text up to 255 characters without formulas or control characters.')
    return value


def parse(raw, filename):
    if not raw or len(raw) > MAX_FILE:
        raise FileProblem('Upload an Excel or CSV file up to 8 MB.')
    ext = PurePosixPath(filename.lower()).suffix
    if ext == '.xlsx':
        rows = _xlsx_rows(raw, max_columns=len(HEADERS), max_rows=MAX_ROWS, max_unpacked=MAX_UNPACKED)
    elif ext == '.csv':
        try:
            rows = csv.reader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True)
        except UnicodeError:
            raise FileProblem('CSV must use UTF-8 encoding.') from None
    else:
        raise FileProblem('Use .xlsx or .csv.')
    try:
        if tuple(next(rows, ())) != HEADERS:
            raise FileProblem('Use the downloaded template without changing any column headings.')
        result, seen = [], set()
        for number, raw_row in enumerate(rows, 2):
            if number > MAX_ROWS + 1:
                raise FileProblem(f'Use at most {MAX_ROWS} data rows.')
            try:
                if all(v is None or v == '' for v in raw_row):
                    continue
                if len(raw_row) != len(HEADERS):
                    raise FileProblem('Keep every template column, including verification.')
                row = dict(zip(HEADERS, map(literal, raw_row)))
                match = CODE.fullmatch(row['product_code'])
                if not match:
                    raise FileProblem('Keep the original P-code as text.')
                product_id = int(match[1])
                if product_id in seen:
                    raise FileProblem('Duplicate product code.')
                seen.add(product_id)
                if not re.fullmatch(r'[0-9a-f]{64}', row['verification']):
                    raise FileProblem('Keep the original verification value.')
                row['new_name'] = new_name(row['new_name'])
                result.append({**row, 'product_id': product_id, 'row_number': number})
            except FileProblem as exc:
                raise FileProblem(f'Row {number}: {exc}') from None
        if not result:
            raise FileProblem('No product rows found.')
        return result
    except (csv.Error, UnicodeError):
        raise FileProblem('Invalid UTF-8 CSV. Save again as CSV UTF-8.') from None


def build_template(rows, kind):
    if len(rows) > MAX_ROWS:
        raise FileProblem(f'Template exceeds {MAX_ROWS} products. Filter and export smaller groups.')
    if kind == 'csv':
        out = io.StringIO(newline='')
        writer = csv.writer(out)
        writer.writerow(HEADERS)
        writer.writerows([safe_text(row.get(h, '')) for h in HEADERS] for row in rows)
        body = out.getvalue().encode('utf-8-sig')
    elif kind == 'xlsx':
        book = Workbook()
        sheet = book.active
        sheet.title = 'Product names'
        sheet.append(HEADERS)
        for row in rows:
            sheet.append([row.get(h, '') for h in HEADERS])
            for cell in sheet[sheet.max_row]:
                cell.data_type = 's'
                cell.number_format = '@'
        for cell in sheet[1]:
            cell.font = Font(bold=True, color='FFFFFF')
            cell.fill = PatternFill('solid', fgColor='3756A5' if cell.column != 5 else '15803D')
        sheet.freeze_panes = 'A2'
        sheet.auto_filter.ref = sheet.dimensions
        for column, width in zip('ABCDEF', (18, 25, 25, 47, 47, 25)):
            sheet.column_dimensions[column].width = width
        out = io.BytesIO()
        book.save(out)
        book.close()
        body = out.getvalue()
    else:
        raise FileProblem('Choose Excel or CSV.')
    if len(body) > MAX_FILE:
        raise FileProblem('Template exceeds 8 MB. Filter and export smaller groups.')
    return body
