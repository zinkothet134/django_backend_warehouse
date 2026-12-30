"""Sale receipt renderer extracted from the existing CHUE print agent.
No token, network printer connection, or print queue side effects.
"""
import os
import html
import io
from decimal import Decimal
from datetime import datetime
from zoneinfo import ZoneInfo

WIDTH = 384
MAX_HEIGHT = 20000

def esc(v):
    return html.escape(str(v if v is not None else ''))

def money(v, mm=False):
    return f'{Decimal(str(v)):,.2f}'.rstrip('0').rstrip('.') + (' ကျပ်' if mm else ' MMK')

def receipt_html(p, *, width=WIDTH):
    # CHUE_BUSINESS_BRANDING_V1
    mm = p.get('language', 'my') == 'my'
    def label(en, my):
        return my if mm else en
    def amount(v):
        return esc(money(v, mm))
    values = {
        'CASH': 'ငွေသား', 'CARD': 'ကတ်ဖြင့်', 'BANK': 'ဘဏ်ငွေလွှဲ', 'KPAY': 'KPay', 'AYA_PAY': 'AYA Pay', 'TRANSFER': 'ဘဏ် / မိုဘိုင်းငွေလွှဲ', 'BANK_TRANSFER': 'ဘဏ်ငွေလွှဲ',
        'MOBILE_TRANSFER': 'မိုဘိုင်းငွေလွှဲ', 'CREDIT': 'အကြွေး',
        'PAID': 'ငွေချေပြီး', 'UNPAID': 'မချေရသေး', 'PARTIAL': 'တစ်စိတ်တစ်ပိုင်း ချေပြီး',
        'UNVERIFIED': 'အတည်မပြုရသေး', 'Walk-in Customer': 'လမ်းကြုံဝယ်ယူသူ',
        'Unknown Product': 'အမည်မသိပစ္စည်း',
    }
    def value(v):
        return esc(values.get(v, v) if mm else {'CASH': 'Cash', 'CARD': 'Card', 'BANK': 'Bank', 'KPAY': 'KPay', 'AYA_PAY': 'AYA Pay', 'TRANSFER': 'Bank / Mobile Transfer', 'BANK_TRANSFER': 'Bank Transfer'}.get(v, v))
    date = datetime.fromisoformat(p['created_at']).astimezone(ZoneInfo('Asia/Yangon')).strftime('%d/%m/%Y %H:%M')
    def table_amount(v):
        return amount(v).removesuffix(" ကျပ်" if mm else " MMK")
    fee = Decimal(str(p.get("delivery_fee") or "0"))
    delivery = ""
    if fee > 0:
        delivery = (f'<div>{label("Merchandise subtotal", "ပစ္စည်းတန်ဖိုး")}: {amount(Decimal(str(p["total_amount"])) - fee)}</div>'
                    f'<div>{label("Delivery fee", "ပို့ဆောင်ခ")}: {amount(fee)}</div>')
    rows = ''.join(f'<tr><td>{idx}</td><td>{value(i["name"])}</td><td>{esc(i["quantity"])}</td><td>{table_amount(i["price"])}</td><td>{table_amount(i["total"])}</td></tr>' for idx, i in enumerate(p['items'], start=1))
    payment = f'<div>{label("Payment status", "ငွေပေးချေမှုအခြေအနေ")}: {value(p["payment_status"])}</div>'
    if p['payment_status'] != 'UNVERIFIED':
        payment += f'<div>{label("Paid for this sale", "ယခုအရောင်းအတွက် ပေးငွေ") if p.get("debt_payment") else label("Received", "လက်ခံရရှိငွေ")}: {amount(p["amount_paid"])}</div><div>{label("Balance due", "ကျန်ရှိပေးရန်ငွေ")}: {amount(p["balance_due"])}</div>'
    if Decimal(str(p.get('return_allowance', '0'))) > 0:
        for en, my, key in [('Return allowance','ပြန်အပ်ပစ္စည်းတန်ဖိုး','return_allowance'),('Refund paid','ပြန်အမ်းငွေ','refund_paid'),('Adjusted total','ပြင်ဆင်ပြီး စုစုပေါင်း','adjusted_total'),('Net received','အသားတင် လက်ခံငွေ','net_paid')]:
            payment += f'<div>{label(en,my)}: {amount(p[key])}</div>'
    if p.get('payment_due_date'):
        payment += f'<div>{label("Payment due", "ငွေချေရမည့်ရက်")}: {esc(p["payment_due_date"])}</div>'
    debt_payment = p.get('debt_payment')
    if debt_payment and Decimal(str(debt_payment.get('old_debt_paid', 0))) > 0:
        payment += '<hr><div><strong>' + label('Checkout payment breakdown', 'ယခုလက်ခံငွေ ခွဲဝေစာရင်း') + '</strong></div>'
        for en, my, key in [('Total received at checkout', 'ယခု စုစုပေါင်းလက်ခံငွေ', 'received'),
                            ('Paid for this sale', 'ယခုအရောင်းအတွက် ပေးငွေ', 'sale_paid'),
                            ('Paid towards previous debts', 'ယခင်အကြွေး ဆပ်ငွေ', 'old_debt_paid')]:
            payment += f'<div>{label(en,my)}: {amount(debt_payment[key])}</div>'
        if Decimal(str(debt_payment.get("opening_balance_paid", 0))) > 0:
            payment += f'<small>{label("Opening balance paid", "စာရင်းဟောင်း အကြွေးဆပ်ငွေ")}: {amount(debt_payment["opening_balance_paid"])}</small><br>'
        for row in debt_payment.get('allocations', []):
            payment += f'<small>#{esc(row["order_id"])}: {amount(row["amount"])}</small><br>'
    account = p.get('account_balance') if p.get('include_customer_balance', True) is True else None
    if account and account.get('status') != 'unlinked':
        payment += '<hr><div><strong>' + label('Customer account (live)', 'ဖောက်သည်၏ အကြွေးစာရင်း') + '</strong></div>'
        if Decimal(str(account.get("opening_due") or 0)) > 0:
            payment += f'<div>{label("Opening balance due", "စာရင်းဟောင်း ရရန်ကျန်ငွေ")}: {amount(account["opening_due"])}</div>'
        for en, my, key in [('Previous orders due', 'ယခင်အရောင်း ကျန်ငွေ', 'previous_sales_due' if 'previous_sales_due' in account else 'previous_due'),
                            ('This order due', 'ယခုအရောင်းကျန်ငွေ', 'current_due'),
                            ('Later orders due', 'နောက်ပိုင်းအရောင်းကျန်ငွေ', 'newer_due')]:
            v = account.get(key)
            if key == 'newer_due' and (v is None or Decimal(str(v)) == 0):
                continue
            payment += f'<div>{label(en,my)}: {amount(v) if v is not None else label("Unverified", "အတည်မပြုရသေး")}</div>'
        if account.get('total_due') is not None:
            payment += f'<div class="total">{label("TOTAL OUTSTANDING", "စုစုပေါင်း ပေးရန်ကျန်ငွေ")}:<br>{amount(account["total_due"])}</div>'
        else:
            payment += f'<div class="total">{label("Known linked balance only", "စာရင်းအရ ပေးရန်ကျန်ငွေ")}:<br>{amount(account["known_due"])}</div>'
            payment += f'<div>{label("Account total not confirmed; review unverified orders or duplicate customer profiles.", "မှတ်ချက် - အကြွေးစာရင်း ပြန်လည်စစ်ဆေးရန် ရှိပါသည်။")}</div>'
        if account.get('as_of'):
            account_date = datetime.fromisoformat(account['as_of']).astimezone(ZoneInfo('Asia/Yangon')).strftime('%d/%m/%Y %H:%M')
            payment += f'<small>{label("Balance as of", "ကျန်ငွေစာရင်း အချိန်")}: {esc(account_date)}</small>'
    elif account:
        payment += f'<div>{label("Customer account not linked; total outstanding unavailable.", "ဖောက်သည်အကောင့် မချိတ်ထားသဖြင့် စုစုပေါင်းကျန်ငွေ မသိရပါ။")}</div>'
    name = esc((p["business"].get("name", "") if "business" in p else os.environ.get('SHOP_NAME', 'ကိုသက်+မခိုင်')))
    desc = esc((p["business"].get("description", "") if "business" in p else os.environ.get('SHOP_DESCRIPTION', 'ဖိနပ်လက်ကားဆိုင်')))
    contact = esc((p["business"].get("contact", "") if "business" in p else os.environ.get('SHOP_CONTACT', 'Viber: 09459839351 / 09256412616')))
    address = esc((p["business"].get(("address_my" if mm else "address"), "") if "business" in p else os.environ.get('SHOP_ADDRESS_MM' if mm else 'SHOP_ADDRESS', label('Pyigyidagon Tsp, 53 Street, 128X129 Street, MDY, MMR', 'ပြည်ကြီးတံခွန်မြို့နယ်၊ ၅၃ လမ်း၊ ၁၂၈ နှင့် ၁၂၉ လမ်းကြား၊ မန္တလေး။'))))
    customer_phone = esc(p.get('customer_phone') or '—')
    customer_address = esc(p.get('customer_address') or '—')
    return f'''<!doctype html><html lang="{label('en', 'my')}"><meta charset="utf-8"><style>
    *{{box-sizing:border-box}}html,body{{margin:0;background:white;color:black}}body{{width:{width}px;padding:12px;font:20px 'Noto Sans Myanmar','Myanmar Sangam MN','Pyidaungsu',Arial,sans-serif;overflow-wrap:anywhere;line-height:1.45}}h2,p{{margin:3px 0}}header,footer{{text-align:center}}header p,small{{font-size:16px}}hr{{border:0;border-top:2px dashed black;margin:10px 0}}table{{width:100%;border-collapse:collapse;table-layout:fixed;font-size:18px}}td,th{{padding:4px 2px;vertical-align:top;text-align:left}}td:nth-child(2),th:nth-child(2){{width:13%;text-align:center}}td:last-child,th:last-child{{width:{32 if width == 576 else 38}%;text-align:right}}.total{{font-weight:bold;font-size:23px}}{'/* CHUE_80MM_LARGE_FONT_V1 */ body {font-size:24px; line-height:1.45;} h2 {font-size:34px; line-height:1.35;} h3 {font-size:24px;} header p, small, footer {font-size:20px;} table {font-size:22px;} td, th {overflow-wrap:anywhere;} .total, .amount {font-size:28px; font-weight:700;} ' if width == 576 else ""}
/* CHUE_RECEIPT_COLUMNS_V1 */
.receipt-currency-v2 {{text-align:right; margin:0 0 3px; font-size:{18 if width == 576 else 14}px; line-height:1.35}}
table.receipt-items-v2 {{width:100%; table-layout:fixed; border-collapse:collapse; font-size:{22 if width == 576 else 16}px}}
.receipt-items-v2 th,.receipt-items-v2 td {{box-sizing:border-box; padding:4px 2px; vertical-align:top; overflow-wrap:anywhere; word-break:normal; line-height:1.45; font-variant-numeric:tabular-nums}}
.receipt-items-v2 th:first-child,.receipt-items-v2 td:first-child {{width:8%;text-align:center}}
.receipt-items-v2 th:nth-child(2),.receipt-items-v2 td:nth-child(2) {{width:31%;text-align:left}}
.receipt-items-v2 th:nth-child(3),.receipt-items-v2 td:nth-child(3) {{width:10%;text-align:center}}
.receipt-items-v2 th:nth-child(4),.receipt-items-v2 td:nth-child(4) {{width:22%;text-align:right}}
.receipt-items-v2 th:nth-child(5),.receipt-items-v2 td:nth-child(5) {{width:29%;text-align:right}}
.receipt-items-v2 th {{font-size:{19 if width == 576 else 14}px; font-weight:700; border-bottom:1px solid #777}}
.receipt-items-v2 tbody tr:not(:last-child) td {{border-bottom:1px dotted #bbb}}
</style>
    <body><header><h2>{name}</h2><p>{desc}</p><p>{address}</p><p>{contact}</p></header><hr><div>{label("Order no.", "ဘောင်ချာအမှတ်")}: REC-{int(p['id']):06d}</div><div>{label("Date", "ရက်စွဲ")}: {date}</div><div>{label("Customer", "ဝယ်ယူသူ")}: {value(p['customer_name'])}</div><div>{label("Phone", "ဖုန်းနံပါတ်")}: {customer_phone}</div><div>{label("Address", "လိပ်စာ")}: {customer_address}</div><div>{label("Payment", "ငွေပေးချေမှု")}: {value(p['payment_method'])}</div><hr><div class="receipt-currency-v2">{label("Amounts in MMK", "ငွေပမာဏ (ကျပ်)")}</div><table class="receipt-items-v2"><thead><tr><th>{label("No.", "စဉ်")}</th><th>{label("Item", "ပစ္စည်း")}</th><th>{label("Qty", "ရံရေ")}</th><th>{label("Rate", "နှုန်း")}</th><th>{label("Total", "စုစုပေါင်း")}</th></tr></thead><tbody>{rows}</tbody></table><hr>{delivery}<div class="total">{label("TOTAL", "စုစုပေါင်းငွေ")}: {amount(p['total_amount'])}</div>{payment}<hr><footer>{esc(p["business"].get("footer_my" if mm else "footer", "")) if "business" in p else label("Thank you for shopping with us!", "ဝယ်ယူအားပေးမှုကို ကျေးဇူးတင်ပါသည်။")}</footer></body></html>'''

def render_receipt(payload, *, preview_path=None, width=WIDTH):
    if type(width) is not int or width not in (384, 576):
        raise ValueError("Unsupported receipt width")
    from PIL import Image
    from playwright.sync_api import sync_playwright

    if len(payload['items']) > 250:
        raise ValueError('Receipt exceeds item limit')
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, timeout=15000)
        try:
            page = browser.new_page(viewport={'width': width, 'height': 800}, device_scale_factor=1)
            page.set_default_timeout(10000)
            page.route('**/*', lambda route: route.abort())
            page.set_content(receipt_html(payload, width=width), wait_until='load')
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
