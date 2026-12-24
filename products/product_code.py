"""Parse the existing tenant-local P-<Product.pk> display code.

Do not parse a variant ID or interpret arbitrary partial SKU searches as codes.
"""
import re

_MY_DIGITS = str.maketrans("၀၁၂၃၄၅၆၇၈၉", "0123456789")
_MAX_PK = 9223372036854775807
_CODE = re.compile(r"P\s*(?:-\s*)?([0-9]+)", re.IGNORECASE | re.ASCII)


def parse_product_code(value):
    if not isinstance(value, str):
        return None
    match = _CODE.fullmatch(value.strip().translate(_MY_DIGITS))
    if not match:
        return None
    digits = match.group(1).lstrip("0")
    if not digits or len(digits) > 19:
        return None
    pk = int(digits)
    return pk if pk <= _MAX_PK else None
