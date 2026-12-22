"""Catalog import format. Reuses the bounded stock spreadsheet reader."""
import csv
import io
import re
import unicodedata
from decimal import Decimal
from pathlib import PurePosixPath

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from inventory.bulk_files import FileProblem, MAX_FILE, _xlsx_rows, cell

MAX_ROWS = 200
HEADERS = ('product_name', 'brand', 'category', 'description', 'size', 'color',
           'attributes', 'sku', 'barcode', 'cost_price', 'wholesale_price', 'retail_price')
MAX_DYNAMIC_ATTRIBUTES = 100
MAX_COLUMNS = len(HEADERS) + MAX_DYNAMIC_ATTRIBUTES
BASE_HEADERS = tuple(h for h in HEADERS if h not in ('size', 'color', 'attributes'))
REQUIRED = {'product_name', 'brand', 'category', 'cost_price', 'wholesale_price', 'retail_price'}
PRICE_KEYS = ('cost_price', 'wholesale_price', 'retail_price')
DIGITS = str.maketrans('၀၁၂၃၄၅၆၇၈၉', '0123456789')


def key(value):
    return ' '.join(unicodedata.normalize('NFKC', str(value)).split()).casefold()


def reference(value):
    value = unicodedata.normalize('NFKC', str(value or '')).strip().upper()
    if not value or len(value) > 80 or any(unicodedata.category(c).startswith('C') for c in value):
        raise FileProblem('Enter a valid unique reference (1–80 characters).')
    return value


def text_value(value, limit, required=False):
    v = unicodedata.normalize('NFC', cell(value))
    if len(v) > limit or (required and not v):
        raise FileProblem(f'Enter text up to {limit} characters.')
    if any(unicodedata.category(c) in ('Cc', 'Cs') for c in v) or v.startswith(('=', '+', '-', '@')):
        raise FileProblem('Control characters and formula-like text are not allowed.')
    return v


def price(value, field):
    s = cell(value).translate(DIGITS)
    # Allow clearly grouped thousands separators, not arbitrary commas.
    if re.fullmatch(r'[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]{1,2})?', s):
        s = s.replace(',', '')
    if not re.fullmatch(r'[0-9]{1,8}(?:\.[0-9]{1,2})?', s):
        raise FileProblem(f'{field} must be a nonnegative amount with up to 8 whole digits and 2 decimals.')
    d = Decimal(s)
    if field != 'cost_price' and d <= 0:
        raise FileProblem(f'{field} must be greater than zero.')
    return format(d, '.2f')


def attributes(value):
    pairs = []
    for part in value.split(';') if value else []:
        if part.count('=') != 1:
            raise FileProblem('Use attribute=value pairs separated by semicolons (e.g. Material=Rubber).')
        name, val = (text_value(v, 100, True) for v in part.split('=', 1))
        pairs.append([name, val])
    if len(pairs) > 10 or len({key(n) for n, _ in pairs}) != len(pairs):
        raise FileProblem('Use at most 10 distinct additional attributes.')
    return pairs


def header_key(value):
    return re.sub(r'[\s-]+', '_', key(value))


def dynamic_columns(attribute_names):
    """Return safe, unambiguous header/name pairs for the current tenant."""
    names = list(attribute_names)
    if len(names) > MAX_DYNAMIC_ATTRIBUTES:
        raise FileProblem(f'Bulk product templates support at most {MAX_DYNAMIC_ATTRIBUTES} configured attributes.')
    columns, seen = [], set()
    for name in names:
        canonical = key(name)
        if not canonical or len(name) > 100 or any(unicodedata.category(c) in ('Cc', 'Cs') for c in name):
            raise FileProblem('A configured attribute has an invalid name. Check Product Variant.')
        if canonical in seen:
            raise FileProblem(f'Attribute "{name}" is ambiguous. Rename duplicate attributes in Product Variant.')
        seen.add(canonical)
        # Prefix reserved/legacy names, formula-like names and literal prefix names
        # so every generated header has an injective mapping back to the catalog.
        header = name.strip()
        if (header_key(name) in HEADERS or canonical.startswith(('attribute:', '=', '+', '-', '@'))):
            header = 'Attribute: ' + header
        columns.append((header, name))
    return columns


def template_headers(attribute_names=None):
    if attribute_names is None:
        return HEADERS  # compatibility with existing templates
    return BASE_HEADERS[:4] + tuple(h for h, _ in dynamic_columns(attribute_names)) + BASE_HEADERS[4:]


def parse(raw, filename, attribute_names=None):
    if not raw or len(raw) > MAX_FILE:
        raise FileProblem('Choose a file up to 2 MB.')
    ext = PurePosixPath(filename.lower()).suffix
    if ext == '.xlsx':
        rows = _xlsx_rows(raw, max_columns=MAX_COLUMNS, max_rows=MAX_ROWS)
    elif ext == '.csv':
        try:
            rows = csv.reader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True)
        except UnicodeError:
            raise FileProblem('CSV must use UTF-8 encoding.') from None
    else:
        raise FileProblem('Use .xlsx or .csv only.')
    result = []
    try:
        head = next(rows, None)
        if not head or len(head) > MAX_COLUMNS:
            raise FileProblem('Invalid spreadsheet header.')
        lookup = {key(h): n for h, n in dynamic_columns(attribute_names or [])}
        names = []
        for raw_header in head:
            header = cell(raw_header)
            static = header_key(header)
            if static in HEADERS:
                names.append(('static', static))
            elif key(header) in lookup:
                names.append(('attribute', lookup[key(header)]))
            else:
                raise FileProblem(f'Unknown column "{header}". Download a current template for this business.')
        if len(set(names)) != len(names) or not REQUIRED.issubset(n for kind, n in names if kind == 'static'):
            raise FileProblem('Use unique headers from the downloaded template. Product_name, brand, category and all three prices are required.')
        for index, raw_row in enumerate(rows, 2):
            if index > MAX_ROWS + 1:
                raise FileProblem('Use at most 200 spreadsheet rows per batch.')
            try:
                if not any(cell(c) for c in raw_row):
                    continue
                if len(raw_row) > len(names):
                    raise FileProblem('Too many columns.')
                cells = dict(zip(names, list(raw_row) + [''] * (len(names) - len(raw_row))))
                values = {n: v for (kind, n), v in cells.items() if kind == 'static'}
                row = {'row_number': index}
                for name, limit in [('product_name', 255), ('brand', 100), ('category', 100),
                                    ('description', 500), ('size', 100), ('color', 100),
                                    ('sku', 50), ('barcode', 100)]:
                    val = values.get(name, '')
                    if name in ('sku', 'barcode') and val not in (None, '') and not isinstance(val, str):
                        raise FileProblem(f'{name} must be stored as text to preserve leading zeros.')
                    row[name] = text_value(val, limit, name in REQUIRED)
                for field in PRICE_KEYS:
                    row[field] = price(values.get(field), field)
                pairs = attributes(text_value(values.get('attributes'), 500))
                for (kind, name), value in cells.items():
                    if kind == 'attribute' and cell(value):
                        pairs.append([name, text_value(value, 100, True)])
                if len({key(n) for n, _ in pairs}) != len(pairs):
                    raise FileProblem('An attribute is specified more than once.')
                row['attributes'] = pairs
                result.append(row)
            except FileProblem as exc:
                raise FileProblem(f'Row {index}: {exc}') from None
    except (csv.Error, UnicodeError):
        raise FileProblem('Invalid CSV. Save as CSV UTF-8 and retry.') from None
    if not result:
        raise FileProblem('No product rows found.')
    return result


def template(kind, attribute_names=None):
    headers = template_headers(attribute_names)
    if kind == 'csv':
        out = io.StringIO(newline='')
        csv.writer(out).writerow(headers)
        return out.getvalue().encode('utf-8-sig')
    if kind != 'xlsx':
        raise FileProblem('Choose xlsx or csv.')
    book = Workbook()
    sheet = book.active
    sheet.title = 'New products'
    sheet.append(headers)
    for c in sheet[1]:
        c.data_type = 's'
        c.fill = PatternFill('solid', fgColor='4546C5')
        c.font = Font(bold=True, color='FFFFFF')
    sheet.freeze_panes = 'A2'
    widths = {'product_name': 29, 'brand': 19, 'category': 21, 'description': 34,
              'sku': 29, 'barcode': 31, 'attributes': 33}
    for i, name in enumerate(headers, 1):
        col = sheet.column_dimensions[get_column_letter(i)]
        col.width = widths.get(name, max(18, min(36, len(name) + 4)))
        if name not in PRICE_KEYS:
            col.number_format = '@'
    out = io.BytesIO()
    book.save(out)
    book.close()
    return out.getvalue()


def generated_codes(row, batch_id):
    # Internal scanner codes, not registered GS1/EAN identifiers.
    prefix = '-'.join((re.sub(r'[^A-Z0-9]', '', row['brand'].upper())[:3] or 'BRN',
                       re.sub(r'[^A-Z0-9]', '', row['category'].upper())[:3] or 'CAT',
                       re.sub(r'[^A-Z0-9]', '', row['product_name'].upper())[:8] or 'PRD'))
    suffix = batch_id.hex[:16].upper() + f"-{row['row_number']:03d}"
    return row['sku'] or f'{prefix}-{suffix}', row['barcode'] or f'CHUE-{suffix}'


def warnings(row):
    cost, wholesale, retail = (Decimal(row[f]) for f in PRICE_KEYS)
    return ([x for x, yes in (('Wholesale price below cost', wholesale < cost),
                              ('Retail price below cost', retail < cost),
                              ('Retail price below wholesale', retail < wholesale),
                              ('Zero purchase cost', cost == 0)) if yes])
