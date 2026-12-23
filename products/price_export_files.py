"""Price reference workbooks, independent of Django and safe for Excel."""

from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


HEADERS = {
    "en": (
        "Product name", "Product code", "SKU", "Variant details",
        "Cost price", "Wholesale price", "Retail price",
    ),
    "my": (
        "ကုန်ပစ္စည်းအမည်", "ပစ္စည်းကုဒ်", "SKU", "အမျိုးကွဲ အချက်အလက်",
        "ဝယ်ဈေး (မူရင်းဈေး)", "လက်ကားဈေး", "လက်လီဈေး",
    ),
}
PRICE_FORMAT = '#,##0.00;[Red](#,##0.00);0.00'
MAX_ROWS = 50_000


class PriceExportLimit(ValueError):
    pass


def text_cell(sheet, text):
    # Product and SKU cells are always literal strings, even if a product
    # name starts with "=" or resembles an Excel formula. Leading zeroes survive.
    cell = WriteOnlyCell(sheet, value=ILLEGAL_CHARACTERS_RE.sub("", str(text or "")))
    cell.data_type = "s"
    cell.alignment = Alignment(vertical="center", wrap_text=True)
    return cell


def price_workbook(rows, language="en"):
    """Return an .xlsx file; each input row is one variant with Decimal prices."""
    wb = Workbook(write_only=True)
    sheet = wb.create_sheet("Price list")
    sheet.freeze_panes = "A2"
    sheet.sheet_view.showGridLines = False
    for index, width in enumerate((42, 18, 32, 42, 22, 22, 22), 1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.row_dimensions[1].height = 32

    heading = []
    for title in HEADERS.get(language, HEADERS["en"]):
        cell = text_cell(sheet, title)
        cell.font = Font(name="Arial", color="FFFFFF", bold=True)
        cell.fill = PatternFill("solid", fgColor="164E63")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        heading.append(cell)
    sheet.append(heading)
    number = 1
    try:
        for row in rows:
            if number > MAX_ROWS:
                raise PriceExportLimit("Price list exceeds the export limit.")
            cells = [text_cell(sheet, item) for item in row[:4]]
            for amount in row[4:7]:
                cell = WriteOnlyCell(sheet, value=amount)
                cell.number_format = PRICE_FORMAT
                cell.alignment = Alignment(horizontal="right", vertical="center")
                cells.append(cell)
            sheet.row_dimensions[number + 1].height = 24
            sheet.append(cells)
            number += 1

        sheet.auto_filter.ref = f"A1:G{number}"
        out = BytesIO()
        wb.save(out)
        return out.getvalue()
    finally:
        # Close write-only sheet even if export generation fails.
        if not sheet.closed:
            sheet.close()
        wb.close()
