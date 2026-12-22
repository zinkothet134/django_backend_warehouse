"""Pure quote and Burmese reply formatting from server-validated variant rows."""
from decimal import Decimal
import hashlib
import json
from .catalog import money

MAX_TOTAL = Decimal('99999999.99')


def make_quote(rows):
    lines, issues = [], []
    total = Decimal('0')
    for row in rows:
        price = Decimal(row['wholesale_price'])
        amount = price * row['quantity']
        reason = None
        if price <= 0:
            reason = 'missing_price'
        elif row['quantity'] > row['checkout_available']:
            reason = 'insufficient_single_location'
        if reason:
            issues.append({'variant':row['id'],'code':reason})
        lines.append({**row, 'line_total':str(amount), 'issue':reason})
        total += amount
    if total <= 0 or total > MAX_TOTAL:
        issues.append({'code':'invalid_total'})
    state = {'lines':lines,'total':str(total)}
    version = hashlib.sha256(json.dumps(state,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    reply = ''
    if not issues:
        reply_lines = ['မင်္ဂလာပါရှင့်။ မှာယူလိုသော ပစ္စည်းစာရင်းလေးပါရှင့်။']
        for line in lines:
            attrs = ', '.join(a['value'] for a in line['attributes'])
            label = f"{line['product_code']} · {line['product_name']} ({line['sku']}{', '+attrs if attrs else ''})"
            reply_lines += [label, f"{line['quantity']} ရံ × {money(line['wholesale_price'])} ကျပ် = {money(line['line_total'])} ကျပ်"]
        reply_lines += [f'စုစုပေါင်း — {money(total)} ကျပ်', 'ပို့ဆောင်ခ မပါသေးပါ။ လက်ကျန်နှင့် ဈေးနှုန်းကို အော်ဒါအတည်ပြုချိန်တွင် ပြန်စစ်ပေးပါမယ်ရှင့်။']
        reply = '\n'.join(reply_lines)
    return {**state, 'issues':issues,'ready':not issues,'quote_version':version,'reply':reply}
