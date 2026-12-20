"""Voucher HTML from existing print agent; local raster rendering only."""
import os
import io
from datetime import datetime
from zoneinfo import ZoneInfo
from .receipt_renderer import WIDTH, MAX_HEIGHT, esc, money

def voucher_html(p, *, width=WIDTH):
    """Render structured server-authored data as escaped HTML, never raw user HTML."""
    # CHUE_BUSINESS_BRANDING_V1
    mm = p['language'] == 'my'
    def label(en, my):
        return my if mm else en
    def trans(v):
        values = {
            'DEFECTIVE': ('Defective', 'ချို့ယွင်း'), 'DAMAGED': ('Damaged', 'ပျက်စီး'),
            'WRONG_SIZE': ('Wrong size', 'ဆိုဒ်မှား'), 'WRONG_PRODUCT': ('Wrong product', 'ပစ္စည်းမှား'),
            'OTHER': ('Other', 'အခြား'), 'QUARANTINE': ('Quarantined at receipt', 'လက်ခံချိန် သီးသန့်ထား'),
            'RESTOCK': ('Restocked at receipt', 'လက်ခံချိန် လက်ကျန်ပြန်ထည့်'),
            'CASH': ('Cash', 'ငွေသား'), 'BANK': ('Bank', 'ဘဏ်ငွေလွှဲ'), 'KPAY': ('KPay', 'KPay'),
            'AYA_PAY': ('AYA Pay', 'AYA Pay'), 'CARD': ('Card', 'ကတ်ဖြင့်'),
            'Walk-in Customer': ('Walk-in Customer', 'လမ်းကြုံဝယ်ယူသူ'), 'Unknown product': ('Unknown product', 'အမည်မသိပစ္စည်း'),
        }
        return esc(values.get(v, (v, v))[1 if mm else 0])
    def heading(en, my, value):
        return f'<div>{esc(label(en,my))}: {esc(value)}</div>'
    dt=datetime.fromisoformat(p['created_at']).astimezone(ZoneInfo('Asia/Yangon')).strftime('%d/%m/%Y %H:%M')
    fields=''.join(f'<div>{esc(f["my" if mm else "en"])}: {trans(f["value"])}</div>' for f in p['fields'])
    sections=[]
    for group in p['sections']:
        rows=[]
        for i in group['items']:
            parts=[f'<strong>{trans(i["name"])}</strong>',heading('SKU','SKU',i['sku']),heading('Quantity','အရေအတွက်',i['quantity'])]
            if i.get('reference'): parts.append(heading('Return reference','ပြန်အပ်အမှတ်',i['reference']))
            if i.get('unit_price') is not None: parts.append(heading('Unit price','တစ်ရံဈေး',money(i['unit_price'],mm)))
            if i.get('location'): parts.append(heading('Location','နေရာ',i['location']))
            for k,en,my in [('reason','Reason','အကြောင်းရင်း'),('disposition','Condition / handling','အခြေအနေ / ကိုင်တွယ်မှု')]:
                if i.get(k): parts.append(f'<div>{esc(label(en,my))}: {trans(i[k])}</div>')
            rows.append('<article>'+''.join(parts)+'</article>')
        sections.append(f'<hr><h3>{esc(group["my" if mm else "en"])}</h3>'+''.join(rows))
    amounts=''.join(f'<div class="amount">{esc(a["my" if mm else "en"])}: {esc(money(a["value"],mm))}</div>' for a in p['amounts'])
    if p.get('payment_method'): amounts+=f'<div>{label("Payment method","ငွေပေးချေမှုနည်းလမ်း")}: {trans(p["payment_method"])}</div>'
    notes=heading('Notes','မှတ်ချက်',p['notes']) if p.get('notes') else ''
    name=esc((p["business"].get("name", "") if "business" in p else os.environ.get('SHOP_NAME','ကိုသက်+မခိုင်'))); desc=esc((p["business"].get("description", "") if "business" in p else os.environ.get('SHOP_DESCRIPTION','ဖိနပ်လက်ကားဆိုင်')))
    contact=esc((p["business"].get("contact", "") if "business" in p else os.environ.get('SHOP_CONTACT','Viber: 09459839351 / 09256412616')))
    address=esc((p["business"].get(("address_my" if mm else "address"), "") if "business" in p else os.environ.get('SHOP_ADDRESS_MM' if mm else 'SHOP_ADDRESS',label('Pyigyidagon Tsp, 53 Street, 128X129 Street, MDY, MMR','ပြည်ကြီးတံခွန်မြို့နယ်၊ ၅၃ လမ်း၊ ၁၂၈ နှင့် ၁၂၉ လမ်းကြား၊ မန္တလေး။'))))
    disclaimer=label('This voucher records a physical movement or exchange; not a new sale or purchase.','ဤပြေစာသည် ပစ္စည်းပြန်အပ် / လဲလှယ်မှု မှတ်တမ်းဖြစ်ပြီး အရောင်း / ဝယ်ယူမှုအသစ် မဟုတ်ပါ။')
    return f'''<!doctype html><html lang="{p['language']}"><meta charset="utf-8"><style>
    *{{box-sizing:border-box}}html,body{{margin:0;background:white;color:black}}body{{width:{width}px;padding:12px;font:20px 'Noto Sans Myanmar','Myanmar Sangam MN','Pyidaungsu',Arial,sans-serif;overflow-wrap:anywhere;line-height:1.45}}header,footer{{text-align:center}}h2,h3,p{{margin:4px 0}}h3{{font-size:20px}}header p,footer{{font-size:16px}}hr{{border:0;border-top:2px dashed black;margin:10px 0}}article{{padding:4px 0;border-bottom:1px dotted black}}.amount{{font-weight:bold}} {'/* CHUE_80MM_LARGE_FONT_V1 */ body {font-size:24px; line-height:1.45;} h2 {font-size:34px; line-height:1.35;} h3 {font-size:24px;} header p, small, footer {font-size:20px;} table {font-size:22px;} td, th {overflow-wrap:anywhere;} .total, .amount {font-size:28px; font-weight:700;} ' if width == 576 else ""}</style><body><header><h2>{name}</h2><p>{desc}</p><p>{address}</p><p>{contact}</p><hr><h2>{esc(p['title_my'] if mm else p['title'])}</h2></header>{heading('Reference','အမှတ်',p['reference'])}{heading('Date','ရက်စွဲ',dt)}{fields}{''.join(sections)}<hr>{amounts}{notes}<footer>{disclaimer}</footer></body></html>'''

def render_voucher(payload, *, preview_path=None, width=WIDTH):
    if type(width) is not int or width not in (384, 576):
        raise ValueError("Unsupported receipt width")
    from PIL import Image
    from playwright.sync_api import sync_playwright

    if sum(len(s['items']) for s in payload['sections']) > 250:
        raise ValueError('Receipt exceeds item limit')
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, timeout=15000)
        try:
            page = browser.new_page(viewport={'width': width, 'height': 800}, device_scale_factor=1)
            page.set_default_timeout(10000)
            page.route('**/*', lambda route: route.abort())
            page.set_content(voucher_html(payload, width=width), wait_until='load')
            page.evaluate('document.fonts.ready')
            size = page.locator('body').bounding_box()
            if not size or size['width'] != width or not 0 < size['height'] <= MAX_HEIGHT:
                raise ValueError('Unexpected receipt dimensions')
            img = Image.open(io.BytesIO(page.locator('body').screenshot())).convert('L')
        finally:
            browser.close()
    if img.width != width or not 0 < img.height <= MAX_HEIGHT:
        raise ValueError('Unexpected receipt dimensions')
    if preview_path is not None:
        img.save(preview_path)
    img = img.point(lambda x: 255 if x < 160 else 0, mode='1')
    output = bytearray(b'\x1b\x40\x1b\x61\x00')
    for y in range(0, img.height, 128):
        part = img.crop((0, y, width, min(y+128, img.height)))
        w, h = width//8, part.height
        output += bytes([29,118,48,0,w%256,w//256,h%256,h//256]) + part.tobytes()
    output += b'\n\n\n\x1d\x56\x01'
    if ((len(output) + 2) // 3) * 4 > 1_300_000:
        raise ValueError("Receipt exceeds native transport size limit")
    return bytes(output)
