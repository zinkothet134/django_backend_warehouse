"""Synthetic exchange voucher. No DB, HTTP or printer use."""
from pathlib import Path
import hashlib
from sales.voucher_renderer import voucher_html, render_voucher

payload = dict(title='Product exchange',title_my='ပစ္စည်းလဲလှယ်ပြေစာ',reference='EXC-000001',created_at='2026-12-12T12:00:00+00:00',fields=[dict(en='Original sale',my='မူလဘောင်ချာ',value='REC-000001'),dict(en='Customer',my='ဝယ်ယူသူ',value='စမ်းသပ်ဖောက်သည် <test>')],sections=[dict(en='Returned footwear',my='ပြန်အပ်ပစ္စည်း',items=[dict(name='စမ်းသပ်ဖိနပ် 9',sku='TEST-9',quantity=1,reason='WRONG_SIZE',unit_price='12000')]),dict(en='Replacement footwear',my='လဲလှယ်ပေးသည့်ပစ္စည်း',items=[dict(name='စမ်းသပ်ဖိနပ် 10',sku='TEST-10',quantity=1,unit_price='15000')])],amounts=[dict(en='Return value',my='ပြန်အပ်ပစ္စည်းတန်ဖိုး',value='12000'),dict(en='Replacement value',my='လဲပေးပစ္စည်းတန်ဖိုး',value='15000'),dict(en='Additional payment received',my='ထပ်မံလက်ခံငွေ',value='3000')],notes='Synthetic test <script>',payment_method='CASH')
hashes=[]
for lang in ('my','en'):
    p={**payload,'language':lang}
    markup=voucher_html(p)
    assert '&lt;test&gt;' in markup and '&lt;script&gt;' in markup and '<script>' not in markup
    path=Path(f'preview_voucher_{lang}.png')
    data=render_voucher(p,preview_path=path)
    assert data.startswith(bytes.fromhex('1b401b6100')) and data.endswith(bytes.fromhex('0a0a0a1d5601'))
    hashes.append(hashlib.sha256(data).hexdigest()); print(lang,len(data),'bytes;',path,hashes[-1])
assert hashes[0]!=hashes[1]
print('PASS: synthetic exchange voucher raster rendering; inspect both PNGs.')
