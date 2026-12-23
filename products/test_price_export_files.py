"""Workbook tests run without a database."""
from decimal import Decimal
from io import BytesIO
from unittest import TestCase

from openpyxl import load_workbook

from .price_export_files import HEADERS, price_workbook


class PriceWorkbookTests(TestCase):
    def test_prices_are_numeric_and_names_are_literal(self):
        rows = [
            ("=1+1", "P-17", "000123", "Shoe: 40; Color: Black", Decimal("10000.50"), Decimal("12500"), Decimal("15000")),
            ("မြန်မာ ဖိနပ်", "P-18", "+0001", "ပုံမှန်", Decimal("0"), Decimal("0"), Decimal("8500.25")),
        ]
        workbook = load_workbook(BytesIO(price_workbook(iter(rows), "my")))
        try:
            sheet = workbook.active
            self.assertEqual(tuple(cell.value for cell in sheet[1]), HEADERS["my"])
            self.assertEqual(sheet["A2"].value, "=1+1")
            self.assertEqual(sheet["A2"].data_type, "s")
            self.assertEqual(sheet["C2"].value, "000123")
            self.assertEqual(sheet["C3"].value, "+0001")
            self.assertEqual(sheet["A3"].value, "မြန်မာ ဖိနပ်")
            self.assertEqual(sheet["E2"].data_type, "n")
            self.assertEqual(sheet["E2"].value, 10000.5)
            self.assertEqual(sheet["F2"].value, 12500)
            self.assertEqual(sheet["G2"].value, 15000)
            self.assertEqual(sheet["E3"].value, 0)
            self.assertEqual(sheet["G3"].value, 8500.25)
            self.assertEqual(sheet.freeze_panes, "A2")
            self.assertEqual(sheet.auto_filter.ref, "A1:G3")
            self.assertEqual(sheet.max_row, 3)
        finally:
            workbook.close()

    def test_empty_catalog_has_header_only(self):
        workbook = load_workbook(BytesIO(price_workbook([], "en")))
        try:
            sheet = workbook.active
            self.assertEqual(tuple(cell.value for cell in sheet[1]), HEADERS["en"])
            self.assertEqual(sheet.max_row, 1)
            self.assertEqual(sheet.auto_filter.ref, "A1:G1")
        finally:
            workbook.close()
