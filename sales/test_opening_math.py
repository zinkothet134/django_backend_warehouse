import unittest
from decimal import Decimal as D
from .opening_math import calculate, money, split_excess


class OpeningMathTests(unittest.TestCase):
    def test_opening_and_correction(self):
        self.assertEqual(calculate("0", "SET", "300000"), (D("300000"), D("300000")))
        self.assertEqual(calculate("300000", "SET", "250000"), (D("-50000"), D("250000")))
        self.assertEqual(calculate("250000", "SET", "260000"), (D("10000"), D("260000")))

    def test_payment_and_zero_remaining(self):
        self.assertEqual(calculate("300000", "PAYMENT", "50000"), (D("-50000"), D("250000")))
        self.assertEqual(calculate("50.25", "PAYMENT", "50.25"), (D("-50.25"), D("0")))

    def test_overpayment_noop_invalid(self):
        for args in [("100", "PAYMENT", "101"), ("100", "PAYMENT", "0"), ("100", "SET", "100"), ("100", "SET", "-1"), ("100", "SET", "0.001"), ("100", "VOID", "10")]:
            with self.assertRaises(ValueError):
                calculate(*args)

    def test_decimal_input(self):
        for value in ["NaN", "Infinity", "-1", "10000000000", "0.001", None]:
            with self.assertRaises(ValueError):
                money(value)
        self.assertEqual(money("123.45"), D("123.45"))

    def test_checkout_opening_first(self):
        self.assertEqual(split_excess("50000", "300000"), (D("50000"), D("0")))
        self.assertEqual(split_excess("350000", "300000"), (D("300000"), D("50000")))
        self.assertEqual(split_excess("50000", "0"), (D("0"), D("50000")))
