"""Synthetic test only: no database, HTTP call or physical print."""
from pathlib import Path
from sales.receipt_renderer import receipt_html, render_receipt

payload = {
    'id': 1, 'created_at': '2026-12-11T12:00:00+00:00',
    'customer_name': 'စမ်းသပ်ဖောက်သည် <test>', 'cashier': 'Test - Admin',
    'payment_method': 'CASH', 'payment_status': 'PARTIAL',
    'total_amount': '24000', 'amount_paid': '10000', 'balance_due': '14000',
    'return_allowance': '0', 'refund_paid': '0', 'adjusted_total': '24000',
    'net_paid': '10000', 'payment_due_date': '2026-12-20',
    'items': [{'name': 'စမ်းသပ်ဖိနပ်', 'quantity': 2, 'price': '12000', 'total': '24000'}],
}
for language in ('my', 'en'):
    p = {**payload, 'language': language}
    assert '&lt;test&gt;' in receipt_html(p)
    path = Path(f'preview_receipt_{language}.png')
    data = render_receipt(p, preview_path=path)
    assert data.startswith(bytes.fromhex('1b401b6100'))
    assert data.endswith(bytes.fromhex('0a0a0a1d5601'))
    print(language, len(data), 'bytes;', path)
print('Rendering test passed. Inspect PNGs for Myanmar glyphs and layout.')
