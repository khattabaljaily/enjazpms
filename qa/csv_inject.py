"""Enjaz Comprehensive Test — 3.5: formula injection in exports. A cashier (add_customers) saves a customer whose name is a formula;
the owner exports. Each exported cell that starts with = + - @ must be neutralised (prefixed with ')."""
import csv, io, sys, zipfile
from kt_common import IDS, U, summary, verdict
from apps.customers.models import Customer
BASE = sys.argv[1]; A = IDS['A']
PAY = '=HYPERLINK("http://evil.example/x","اضغط هنا")'
cash = U(BASE, 'a_cash')
c, j = cash.js('/customers/api/create/', {'name': PAY, 'phone': '0911111111'})
cu = Customer.objects.filter(tenant_id=A, name=PAY).first()
print('cashier creates formula customer:', c, str(j)[:100], 'saved:', bool(cu))
if not cu:
    cu = Customer.objects.create(tenant_id=A, name=PAY)
own = U(BASE, 'a_owner')
import urllib.request
for path in ('/customers/api/export/', '/reports/sales/customer-balances/export/', '/reports/sales/by-customer/export/'):
    r = own.w.op.open(urllib.request.Request(BASE + path, headers={'Referer': BASE + '/'}), timeout=60)
    raw, ct = r.read(), r.headers.get('Content-Type', '')
    cells = []
    if raw[:2] == b'PK':  # xlsx
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(raw))
        cells = [str(v) for ws in wb.worksheets for row in ws.iter_rows(values_only=True) for v in row if v is not None]
    else:
        txt = raw.decode('utf-8-sig', 'replace')
        cells = [v for row in csv.reader(io.StringIO(txt)) for v in row]
    hit = [v for v in cells if v.startswith('=HYPERLINK')]
    verdict(not hit, f'3.5 export {path} neutralises a formula in a customer name', f'{r.getcode()} {ct[:40]} raw formula cells={len(hit)} {hit[:1]}')
summary('csv_inject')
