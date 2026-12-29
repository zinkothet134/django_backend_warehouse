"""Bounded spreadsheet parser and safe templates; never executes formulas."""
import csv
import io
import re
import zipfile
from decimal import Decimal, InvalidOperation
from pathlib import PurePosixPath
from xml.etree import ElementTree
from openpyxl.utils.cell import coordinate_from_string, column_index_from_string
from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.datavalidation import DataValidation
from products.pack_sizes import PACK_SIZES

MAX_FILE = 2 * 1024 * 1024
MAX_UNPACKED = 12 * 1024 * 1024
MAX_ROWS = 2000
# Preserve the shared 2 MB/12 MB limits for bulk product creation.
STOCK_MAX_FILE = 8 * 1024 * 1024
STOCK_MAX_UNPACKED = 32 * 1024 * 1024
MAX_COLUMNS = 12
MAX_QTY = 1000000
MAX_STOCK = 2147483647
HEADERS = ('batch_reference','sku','product','variant','warehouse','wholesale_price','quantity')
PACK_HEADER = 'online_wholesale_pack_size'
ALIASES = {'reference':'batch_reference','batch_reference':'batch_reference','sku':'sku','product':'product','product_name':'product','variant':'variant','warehouse':'warehouse','location':'warehouse','wholesale_price':'wholesale_price','quantity':'quantity','received_qty':'quantity','quantity_received':'quantity','pack_size':PACK_HEADER,PACK_HEADER:PACK_HEADER}
_DIGITS = str.maketrans('၀၁၂၃၄၅၆၇၈၉','0123456789')


class FileProblem(ValueError):
    pass


def safe_text(value):
    s = str(value)
    return "'"+s if s.lstrip().startswith(('=','+','-','@')) or s.startswith(('\t','\r','\n')) else s


def cell(value):
    if value is None: return ''
    if isinstance(value,bool): raise FileProblem('Boolean cells are not allowed.')
    if isinstance(value,(int,float,Decimal)):
        try:
            n=Decimal(str(value))
            if not n.is_finite(): raise FileProblem('Invalid numeric cell.')
            return format(n,'f')
        except InvalidOperation: raise FileProblem('Invalid numeric cell.') from None
    if not isinstance(value,str): raise FileProblem('Use text or number cells, not dates or other types.')
    if len(value)>500: raise FileProblem('A cell exceeds 500 characters.')
    return value.strip()


def quantity(value, mode):
    s=cell(value).translate(_DIGITS)
    if not re.fullmatch(r'\d{1,7}(?:\.0+)?',s,flags=re.ASCII): raise FileProblem('Quantity must be a whole number.')
    n=int(Decimal(s))
    if n>MAX_QTY or n<0 or (mode=='RECEIVE' and n==0):
        raise FileProblem('Quantity outside allowed range (receive: 1–1,000,000; count: 0–1,000,000).')
    return n


def _xlsx_rows(raw, *, max_columns=MAX_COLUMNS, max_rows=MAX_ROWS, max_unpacked=MAX_UNPACKED):
    # Bound all decompression and reject unsupported OOXML features before parsing.
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries=archive.infolist()
            if len(entries)>200 or sum(x.file_size for x in entries)>max_unpacked:
                raise FileProblem('Excel file expands beyond the permitted size.')
            if len({x.filename for x in entries})!=len(entries): raise FileProblem('Excel file contains duplicate archive members.')
            for entry in entries:
                path=entry.filename.lower(); parts=PurePosixPath(entry.filename).parts
                if entry.flag_bits&1 or '..' in parts or entry.filename.startswith('/') or '\\' in entry.filename or 'vbaproject' in path or 'externallinks' in path:
                    raise FileProblem('Encrypted, macro-enabled or external-linked workbooks are not supported.')
                if path.endswith(('.xml','.rels')):
                    xml=archive.read(entry).replace(b'\0',b'').upper()
                    if b'<!DOCTYPE' in xml or b'<!ENTITY' in xml: raise FileProblem('Unsafe XML in workbook.')
                    if path.startswith('xl/worksheets/') and path.endswith('.xml'):
                        # Do not trust worksheet dimensions: sparse cell coordinates
                        # can otherwise cause huge row allocations in openpyxl.
                        for node in ElementTree.fromstring(archive.read(entry)).iter():
                            tag = node.tag.rsplit('}', 1)[-1]
                            if tag == 'row' and int(node.get('r', '0')) > max_rows + 1:
                                raise FileProblem(f'Workbook exceeds {max_rows} data rows.')
                            if tag == 'c':
                                col, row = coordinate_from_string(node.get('r', ''))
                                if row > max_rows + 1 or column_index_from_string(col) > max_columns:
                                    raise FileProblem('Workbook exceeds the row or column limit.')
        book=load_workbook(io.BytesIO(raw),read_only=True,data_only=False,keep_links=False)
        try:
            if len(book.worksheets)!=1: raise FileProblem('Use a workbook with exactly one worksheet.')
            sheet=book.worksheets[0]
            if not sheet._worksheet_path.startswith('xl/worksheets/') or not sheet._worksheet_path.lower().endswith('.xml'):
                raise FileProblem('Nonstandard worksheet location. Save as a standard .xlsx workbook.')
            if (sheet.max_row or 0)>max_rows+1 or (sheet.max_column or 0)>max_columns:
                raise FileProblem('Workbook exceeds the row or column limit.')
            sheet.reset_dimensions()
            for i,row in enumerate(sheet.iter_rows(),1):
                if i>max_rows+1: raise FileProblem(f'Workbook exceeds {max_rows} data rows.')
                if len(row)>max_columns: raise FileProblem('Workbook exceeds the column limit.')
                if any(c.data_type in ('f','e') for c in row): raise FileProblem('Formula and error cells are not allowed; paste values instead.')
                yield [c.value for c in row]
        finally: book.close()
    except FileProblem: raise
    except Exception: raise FileProblem('Cannot read this Excel workbook. Save as a standard .xlsx or UTF-8 CSV.') from None


def read_table(raw, filename, require_quantity=True):
    if not raw or len(raw)>STOCK_MAX_FILE: raise FileProblem('Upload a file up to 8 MB.')
    ext=PurePosixPath(filename.lower()).suffix
    if ext=='.csv':
        try: rows=csv.reader(io.StringIO(raw.decode('utf-8-sig'),newline=''),strict=True)
        except UnicodeError: raise FileProblem('CSV must use UTF-8 encoding.') from None
    elif ext=='.xlsx': rows=_xlsx_rows(raw, max_unpacked=STOCK_MAX_UNPACKED)
    else: raise FileProblem('Use .xlsx or .csv (not .xls or .xlsm).')
    try:
        header=next(rows,None)
        if not header or len(header)>MAX_COLUMNS: raise FileProblem('Invalid or missing header.')
        names=[]
        for v in header:
            n=re.sub(r'[\s-]+','_',cell(v).lower())
            names.append(ALIASES.get(n,n))
        if any(n not in (*HEADERS, PACK_HEADER) for n in names) or len(set(names))!=len(names) or 'sku' not in names or (require_quantity and not {'quantity','batch_reference'}.issubset(names)):
            raise FileProblem('Use unique supported headers; Batch_reference, SKU and Quantity are required for stock uploads.')
        result=[]
        for index,row in enumerate(rows,2):
            if index>MAX_ROWS+1: raise FileProblem(f'Use no more than {MAX_ROWS} data rows per batch.')
            try:
                values=[cell(v) for v in row]
            except FileProblem as e: raise FileProblem(f'Row {index}: {e}') from None
            if not any(values): continue
            if len(values)>len(names): raise FileProblem(f'Row {index}: too many columns.')
            values+=['']*(len(names)-len(values))
            rec=dict(zip(names,values));rec['row_number']=index
            if not rec['sku'] or len(rec['sku'])>51: raise FileProblem(f'Row {index}: enter a valid SKU as text.')
            result.append(rec)
        if not result: raise FileProblem('No data rows were found.')
        return result
    except (csv.Error,UnicodeError): raise FileProblem('Invalid UTF-8 CSV. Save the file again as CSV UTF-8.') from None


def _match_meta(value, expected):
    return value in (str(expected).strip(),safe_text(expected).strip())


def match_rows(records, approved, reference, warehouse, mode):
    # Resolve exactly one approved SKU, including CSV formula-safe escaped SKUs.
    mapping={}
    for row in approved:
        for key in {row['sku'],safe_text(row['sku'])}:mapping.setdefault(key,[]).append(row)
    seen=set(); result=[]
    for rec in records:
        n=rec['row_number']; matches=mapping.get(rec['sku'],[])
        if len(matches)!=1: raise FileProblem(f'Row {n}: SKU is not uniquely approved for this batch.')
        item=matches[0];pk=item['id']
        if pk in seen: raise FileProblem(f'Row {n}: duplicate SKU.')
        seen.add(pk)
        if not _match_meta(rec.get('batch_reference',''), reference):
            raise FileProblem(f'Row {n}: batch reference does not match this approval.')
        expect={'batch_reference':reference,'product':item['product'],'variant':item['variant'],'warehouse':warehouse}
        for k,v in expect.items():
            if rec.get(k) and not _match_meta(rec[k],v): raise FileProblem(f'Row {n}: {k} differs from the approved list.')
        if rec.get('wholesale_price'):
            try:
                if Decimal(rec['wholesale_price'].replace(',','').translate(_DIGITS))!=Decimal(item['wholesale_price']): raise InvalidOperation
            except (InvalidOperation,ValueError): raise FileProblem(f'Row {n}: wholesale price differs from the approved list.') from None
        try: qty=quantity(rec.get('quantity',''),mode)
        except FileProblem as e:raise FileProblem(f'Row {n}: {e}') from None
        row = {'variant_id':pk,'quantity':qty}
        if rec.get(PACK_HEADER, '') != '':
            if PACK_HEADER not in item:
                raise FileProblem(f'Row {n}: this older approval does not support bundle edits. Create a new approval.')
            try:
                size = pack_size(rec[PACK_HEADER])
            except FileProblem as e:
                raise FileProblem(f'Row {n}: {e}') from None
            if size != item[PACK_HEADER]:
                row.update(pack_before=item[PACK_HEADER], pack_after=size)
        result.append(row)
    if seen!={x['id'] for x in approved}: raise FileProblem('Upload exactly one row for every approved SKU. No approved rows may be omitted.')
    return sorted(result,key=lambda x:x['variant_id'])


def pack_size(value):
    s = cell(value).translate(_DIGITS)
    if not re.fullmatch(r'[0-9]{1,2}(?:\.0+)?', s) or int(Decimal(s)) not in PACK_SIZES:
        raise FileProblem('Bundle size must be 0 (not configured) or a whole number from 3 to 10.')
    return int(Decimal(s))


def build_template(reference, warehouse, approved, ext):
    rows=[[reference,r['sku'],r['product'],r['variant'],warehouse,r['wholesale_price'],''] for r in approved]
    headers = HEADERS
    if approved and all(PACK_HEADER in r for r in approved):
        headers = (*HEADERS, PACK_HEADER)
        for row, approved_row in zip(rows, approved):
            row.append(str(approved_row[PACK_HEADER]))
    if ext=='csv':
        f=io.StringIO(newline='');w=csv.writer(f);w.writerow(headers);w.writerows([[safe_text(x) for x in r] for r in rows]);return f.getvalue().encode('utf-8-sig')
    book=Workbook();sheet=book.active;sheet.title='Stock import';sheet.append(headers)
    for row in rows:
        sheet.append(row)
        for c in sheet[sheet.max_row]: c.data_type='s'
    sheet.freeze_panes='A2';sheet.auto_filter.ref=sheet.dimensions
    for col,width in zip('ABCDEFG',(23,26,35,30,28,18,14)):sheet.column_dimensions[col].width=width
    if PACK_HEADER in headers:
        sheet.column_dimensions['H'].width=32
        validation = DataValidation(type='list', formula1='"' + ','.join(map(str, PACK_SIZES)) + '"',
                                    allow_blank=True, showErrorMessage=True, showInputMessage=True)
        validation.errorTitle = 'Invalid bundle size'
        validation.error = 'Choose 3–10 pairs or 0 to disable online wholesale ordering.'
        validation.promptTitle = 'Pairs per bundle'
        validation.prompt = 'Blank = keep current size; 0 = not configured. Admin only.'
        sheet.add_data_validation(validation)
        validation.add(f'H2:H{len(rows)+1}')
    f=io.BytesIO();book.save(f);book.close();return f.getvalue()


def stock_after(before, quantity_value, mode):
    value=before+quantity_value if mode=='RECEIVE' else quantity_value
    if not 0<=value<=MAX_STOCK:raise FileProblem('Stock would exceed supported limits.')
    return value
