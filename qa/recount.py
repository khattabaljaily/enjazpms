"""Recount the report's summary line from its own findings tables (KT-n = application, KT-Sn = server)."""
import re, sys
f = sys.argv[1]; s = open(f).read()
def count(pat):
    c = {'🔴': 0, '🟠': 0, '🟡': 0}
    for m in re.finditer(pat, s, re.M):
        c[m.group(1)] += 1
    return c
app = count(r'^\| KT-\d+ \| (🔴|🟠|🟡) ')
srv = count(r'^\| KT-S\d+ \| (🔴|🟠|🟡) ')
tot = {k: app[k] + srv[k] for k in app}
fmt = lambda c: f"🔴 {c['🔴']} · 🟠 {c['🟠']} · 🟡 {c['🟡']}"
line = f"- **العدد حتى الآن:** {fmt(tot)} (التطبيق: {fmt(app)}، والخادم: {fmt(srv)}) (المُصلح منها: 0 — المرحلة الأولى اختبار بلا إصلاح)."
s = re.sub(r'^- \*\*العدد حتى الآن:\*\*.*$', line, s, count=1, flags=re.M)
open(f, 'w').write(s); print(f.split('/')[-3] if '/' in f else f, line)
