"""Deterministic, tenant-local catalog formatting. Never include cost prices."""
from decimal import Decimal
import hashlib
import json


def product_code(product_id):
    return f'P-{product_id}'


def code_line(code):
    return f'ကုန်ပစ္စည်းကုဒ်: {code}'


def money(value):
    return f'{Decimal(value):,.2f}'.rstrip('0').rstrip('.')


def make_preview(product_id, name, rows, bundle_size):
    code = product_code(product_id)
    prefix = code_line(code)
    lines = [prefix, name, f'{bundle_size} ရံတစ်တွဲ' if bundle_size > 1 else 'လက်ကားဈေးနှုန်း']
    for row in rows:
        attributes = ', '.join(a['value'] for a in row['attributes'])
        description = f"{row['sku']} ({attributes})" if attributes else row['sku']
        lines.append(f"{description} — {money(row['wholesale_price'])} ကျပ်/ရံ")
    prices = {Decimal(row['wholesale_price']) for row in rows}
    if bundle_size > 1 and len(prices) == 1:
        lines.append(f'တစ်တွဲဈေး — {money(next(iter(prices)) * bundle_size)} ကျပ်')
    elif bundle_size > 1:
        lines.append('အရောင်/ဆိုဒ်အလိုက် တွဲဈေး ကွာခြားနိုင်ပါသည်။')
    lines.append('မှာယူလိုပါက ပစ္စည်းကုဒ်၊ စိတ်ကြိုက်အရောင်၊ ဆိုဒ်နှင့် အရေအတွက်ကို Viber မှာ ပို့ပေးပါရှင့်။')
    caption = '\n'.join(lines)
    state = {'product_id':product_id,'product_code':code,'product_name':name,'variants':rows,'bundle_size':bundle_size}
    version = hashlib.sha256(json.dumps(state, ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    return {**state,'caption':caption,'preview_version':version}
