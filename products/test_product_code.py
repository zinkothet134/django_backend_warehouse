import unittest
from .product_code import parse_product_code


class ParseProductCodeTests(unittest.TestCase):
    def test_canonical_and_lowercase(self):
        self.assertEqual(parse_product_code("P-50"), 50)
        self.assertEqual(parse_product_code("p-50"), 50)

    def test_convenient_input_formats(self):
        for value in (" P-050 ", "P50", "P 50", "P - 50", "P-၅၀"):
            self.assertEqual(parse_product_code(value), 50)

    def test_exact_not_partial(self):
        self.assertEqual(parse_product_code("P-500"), 500)
        for value in ("P-50 extra", "50", "SKU-P-50", "P-50.0", "P--50", "P-50A"):
            self.assertIsNone(parse_product_code(value))

    def test_no_zero_overflow_or_invalid_input(self):
        for value in ("P-0", "P-000", "P-9223372036854775808", "P-" + "9"*10000, "", None, 50):
            self.assertIsNone(parse_product_code(value))
        self.assertEqual(parse_product_code("P-9223372036854775807"), 9223372036854775807)
