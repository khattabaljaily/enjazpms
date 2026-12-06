"""Enjaz Comprehensive Test — 3.11: the in-app tenant backup really restores. Fingerprint every tenant table (row count + hash of all
columns), owner A creates a backup (settings), data changes, platform root restores it; A must equal the fingerprint
taken at backup time, and tenant B must be untouched. Run like ops.py. Destructive for tenant A's later rows (test DB only)."""
import hashlib
import sys

from kt_common import IDS, PW, U, summary, verdict
from django.db import connection
from apps.core.models import TenantBackup
from apps.customers.models import Customer

BASE = sys.argv[1]
A, B, o = IDS['A'], IDS['B'], IDS['objs']['a']


def tenant_tables():
    with connection.cursor() as c:
        c.execute("SELECT TABLE_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND COLUMN_NAME = 'tenant_id'")
        return sorted(r[0] for r in c.fetchall())


RAW = {}


def fingerprint(tid):  # datetimes compared to the second (the backup keeps seconds only: recorded as a finding)
    fp = {}
    with connection.cursor() as c:
        for t in tenant_tables():
            c.execute(f'SELECT * FROM `{t}` WHERE tenant_id = %s ORDER BY 1', [tid])
            rows = [tuple(v.replace(microsecond=0) if hasattr(v, 'microsecond') else v for v in r) for r in c.fetchall()]
            fp[t] = (len(rows), hashlib.sha256(repr(rows).encode()).hexdigest()[:16])
            RAW[t] = rows
    return fp


def differ(x, y):
    return sorted(t for t in set(x) | set(y) if x.get(t) != y.get(t))


own = U(BASE, 'a_owner')
fpB0 = fingerprint(B)
fpA0 = fingerprint(A)
c, j = own.js('/settings/backup/create/', {})
bk = TenantBackup.objects.filter(tenant_id=A).order_by('-pk').first()
verdict(c == 200 and bk is not None, 'control: owner A creates a backup from settings', f'{c} {str(j)[:120]} backup={bk and bk.pk}')
fpA_backup = fingerprint(A)
RAW_BACKUP = {k: list(v) for k, v in RAW.items()}
# change tenant A after the backup: a new customer, a renamed one, a new sale
Customer.objects.create(tenant_id=A, name='عميل بعد النسخة')
Customer.objects.filter(pk=o['cust2']).update(name='اسم معدّل بعد النسخة')
own.js('/sales/create/', {'action': 'confirm', 'header': {'customer_id': o['cust'], 'stock_id': None, 'payment_method': 'cash'},
                          'lines': [{'item_id': o['item0'], 'quantity': 1, 'unit_price': '100'}]})
verdict(differ(fpA_backup, fingerprint(A)), 'control: tenant A really changed after the backup', differ(fpA_backup, fingerprint(A))[:5])
root = U(BASE, 'kt_root')
c, j = root.js(f'/system/backup/restore/{bk.pk}/', {})
fpA1 = fingerprint(A)
RAW_AFTER = {k: list(v) for k, v in RAW.items()}
# by design: the activity log keeps the restore itself, and tenant_backups lists the backup that was just used
d = [t for t in differ(fpA_backup, fpA1) if t not in ('activity_logs', 'tenant_backups')]
verdict(c == 200 and not d, '3.11 restore brings tenant A back exactly to the backup (every tenant table)', f'{c} {str(j)[:120]} differing tables={d[:12]}')
for t in d[:8]:
    x, y = RAW_BACKUP.get(t, []), RAW_AFTER.get(t, [])
    sx, sy = set(x), set(y)
    print(f'   {t}: rows {len(x)}->{len(y)}; only at backup: {list(sx - sy)[:1]}; only after restore: {list(sy - sx)[:1]}'[:600])
dB = differ(fpB0, fingerprint(B))
verdict(not dB, '3.11 restoring tenant A does not touch tenant B', dB[:8])
c, _ = U(BASE, 'a_owner').w.req('/', follow=False)
verdict(c == 200, '3.11 tenant A owner can log in and open the dashboard after restore', c)
summary('backup_restore')
