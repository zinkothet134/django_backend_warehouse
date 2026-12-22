"""Conservative offline rules for pasted wholesale chat. No AI, network or persistence."""
import re

MAX_MESSAGE = 5000
MAX_LINES = 20
MAX_PAIRS = 100000
_TRANSLATE = str.maketrans('၀၁၂၃၄၅၆၇၈၉–—−', '0123456789---')
_CODE = re.compile(r'(?<![A-Za-z0-9_-])P\s*-\s*([0-9]{1,18})(?![0-9])', re.I)
_SKU = re.compile(r'(?<![A-Za-z0-9_-])[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9\u1000-\u109f]+)+')
_PACK = re.compile(r'(?:(?:တစ်|1)\s*တွဲ\s*(?:မှာ|ကို|လျှင်)?\s*([0-9]+)\s*(?:ရံ|pairs?)|([0-9]+)\s*(?:ရံ|pairs?)\s*(?:တစ်\s*တွဲ|1\s*တွဲ|per\s+bundle))', re.I)
_QUANTITY = re.compile(r'(?<![0-9,.\-])([0-9]+)\s*(?P<unit>အ?တွဲ|ရံ|bundles?\b|pairs?\b)', re.I)
_REVERSE_QUANTITY = re.compile(r'(?P<unit>အ?တွဲ|ရံ|bundles?\b|pairs?\b)\s*[:=]?\s*([0-9]+)(?![0-9,.])', re.I)
_POLITE = re.compile(r'မင်္ဂလာပါ(?:ရှင့်|ရှင်)?|လိုချင်ပါတယ်(?:ရှင့်|ရှင်)?|လိုချင်တယ်|မှာယူချင်ပါတယ်|မှာချင်ပါတယ်|မှာပေးပါ|ယူမယ်|ယူပါမယ်|ပေးပါ(?:ရှင့်|ရှင်)?|please|\border\b', re.I)


def positive(value):
    if not isinstance(value, str) or len(value) > 6:
        return None
    result = int(value)
    return result if 1 <= result <= MAX_PAIRS else None


def parse_line(line):
    text = line.translate(_TRANSLATE)
    codes = list(dict.fromkeys('P-'+m.group(1) for m in _CODE.finditer(text)))
    # Match reference codes with normalized digits, but preserve real SKU spelling.
    original = list(line)
    for match in _CODE.finditer(text):
        original[match.start():match.end()] = ' ' * (match.end()-match.start())
    work = ''.join(original)
    skus = list(dict.fromkeys(m.group(0) for m in _SKU.finditer(work)))[:10]
    work = _SKU.sub(' ', work).translate(_TRANSLATE)
    packs = list(_PACK.finditer(work))
    bundle_size = positive(packs[0].group(1) or packs[0].group(2)) if len(packs) == 1 else None
    work = _PACK.sub(' ', work)
    amounts = list(_QUANTITY.finditer(work))
    reverse = list(_REVERSE_QUANTITY.finditer(_QUANTITY.sub(' ', work)))
    quantities = [(m.group(1), m.group('unit')) for m in amounts]
    quantities += [(m.group(2), m.group('unit')) for m in reverse]
    quantity, unit = None, 'pairs'
    warnings = []
    if len(quantities) == 1:
        number, raw_unit = quantities[0]
        quantity = positive(number)
        unit = 'bundles' if 'တွဲ' in raw_unit or raw_unit.lower().startswith('bundle') else 'pairs'
        if quantity is None: warnings.append('quantity_invalid')
    elif len(quantities) > 1:
        warnings.append('multiple_quantities')
    else:
        warnings.append('quantity_missing')
    if len(codes)+len(skus) > 1:
        quantity = None
        warnings.append('multiple_references')
    if unit == 'bundles' and not bundle_size:
        warnings.append('bundle_size_missing')
    work = _REVERSE_QUANTITY.sub(' ', _QUANTITY.sub(' ', work))
    hint = ' '.join(_POLITE.sub(' ', work).strip(' \t:၊။,;!?-').split())[:150]
    return {'source':line[:300], 'codes':codes, 'skus':skus, 'search_hint':hint,
            'quantity':quantity, 'unit':unit, 'bundle_size':bundle_size,
            'warnings':warnings}


def parse_message(message):
    lines = [x.strip() for x in message.splitlines() if x.strip()]
    if len(message) > MAX_MESSAGE or len(lines) > MAX_LINES:
        raise ValueError('Paste up to 5,000 characters and 20 non-empty lines.')
    return [parse_line(line) for line in lines]
