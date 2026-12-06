import re, sys, pathlib
root = pathlib.Path(sys.argv[1])
MAP = [
    (r'https://cdn\.jsdelivr\.net/npm/bootstrap@5\.3\.0/dist/css/bootstrap\.rtl\.min\.css', 'vendor/bootstrap-5.3.0/bootstrap.rtl.min.css'),
    (r'https://cdn\.jsdelivr\.net/npm/bootstrap@5\.3\.0/dist/js/bootstrap\.bundle\.min\.js', 'vendor/bootstrap-5.3.0/bootstrap.bundle.min.js'),
    (r'https://code\.jquery\.com/jquery-3\.7\.1\.min\.js', 'vendor/jquery-3.7.1.min.js'),
    (r'https://cdn\.datatables\.net/1\.13\.6/js/jquery\.dataTables\.min\.js', 'vendor/datatables-1.13.6/jquery.dataTables.min.js'),
    (r'https://cdn\.datatables\.net/1\.13\.6/js/dataTables\.bootstrap5\.min\.js', 'vendor/datatables-1.13.6/dataTables.bootstrap5.min.js'),
    (r'https://cdn\.datatables\.net/1\.13\.6/css/dataTables\.bootstrap5\.min\.css', 'vendor/datatables-1.13.6/dataTables.bootstrap5.min.css'),
    (r'https://cdn\.jsdelivr\.net/npm/chart\.js@4\.4\.0/dist/chart\.umd\.min\.js', 'vendor/chartjs-4.4.0/chart.umd.min.js'),
    (r'https://cdn\.jsdelivr\.net/npm/chart\.js(?=["\'])', 'vendor/chartjs-4.4.0/chart.umd.min.js'),
    (r'https://cdnjs\.cloudflare\.com/ajax/libs/font-awesome/6\.4\.0/css/all\.min\.css', 'vendor/fontawesome-6.4.0/css/all.min.css'),
    (r'https://fonts\.googleapis\.com/css2\?family=Cairo[^"\')]*', 'vendor/fonts/cairo.css'),
    (r'https://fonts\.googleapis\.com/css2\?family=Aref\+Ruqaa[^"\')]*', 'vendor/fonts/aref-ruqaa.css'),
]
PRECONNECT = re.compile(r'[ \t]*<link\s+rel="preconnect"\s+href="https://fonts\.(googleapis|gstatic)\.com"[^>]*>[ \t]*\n?')
SKIP = {'sales/templates/sales/email/invoice_email.html'}   # البريد يُقرأ في برنامج المستلم، لا في متصفح النظام
changed = []
for f in sorted(list((root / 'apps').rglob('*.html')) + list((root / 'templates').rglob('*.html')) if (root / 'templates').exists() else (root / 'apps').rglob('*.html')):
    rel = str(f.relative_to(root / 'apps')) if 'apps' in f.parts else str(f)
    if any(rel.endswith(s) for s in SKIP):
        continue
    s = f.read_text(encoding='utf-8'); o = s
    s = PRECONNECT.sub('', s)
    for pat, path in MAP:
        s = re.sub(pat, "{% static '" + path + "' %}", s)
    if s != o:
        if not re.search(r'{%\s*load\s+[^%]*\bstatic\b', s):
            m = re.search(r'{%\s*extends\s+[^%]+%}\s*\n', s)
            s = (s[:m.end()] + '{% load static %}\n' + s[m.end():]) if m else '{% load static %}\n' + s
        f.write_text(s, encoding='utf-8'); changed.append(rel)
for f in sorted((root / 'static' / 'css').rglob('*.css')):
    s = f.read_text(encoding='utf-8'); o = s
    s = re.sub(r"@import\s+url\(['\"]?https://fonts\.googleapis\.com/css2\?family=Cairo[^)]*\)\s*;", "@import url('../vendor/fonts/cairo.css');", s)
    if s != o:
        f.write_text(s, encoding='utf-8'); changed.append(str(f.relative_to(root)))
f = root / 'apps/store/views.py'
s = f.read_text(encoding='utf-8'); o = s
s = PRECONNECT.sub('', s)
s = re.sub(r'https://fonts\.googleapis\.com/css2\?family=Cairo[^"]*', '{static("vendor/fonts/cairo.css")}', s)
s = s.replace('https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css', '{static("vendor/fontawesome-6.4.0/css/all.min.css")}')
if s != o:
    if 'from django.templatetags.static import static' not in s:
        m = re.search(r'^(import |from )', s, re.M)
        s = s[:m.start()] + 'from django.templatetags.static import static\n' + s[m.start():]
    f.write_text(s, encoding='utf-8'); changed.append('store/views.py')
print(len(changed), 'files'); print('\n'.join(changed))
