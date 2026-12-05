"""
اختبار خطاب 2026-12-05 — KT-33 (enjazims: KT-35): مكتبات الواجهة (Bootstrap وjQuery وDataTables وChart.js
وFont Awesome والخطوط) كانت تُحمَّل من شبكات CDN بلا نسخة محلية؛ فبغياب الإنترنت أو حجب تلك النطاقات تختفي
الأيقونات وتبقى القوائم مفتوحة والجداول فارغة. الآن كلها في static/vendor.
فحص ساكن دائم: لا صفحة تحمّل شيئاً من نطاق خارجي، وكل ملف vendor مشار إليه موجود. فشل قبل الإصلاح.
والتحقق الحي في المتصفح مع حجب النطاقات الخارجية: qa/pw_offline_cdn.py.
"""
import pathlib
import re

from django.conf import settings
from django.test import SimpleTestCase

EXTERNAL = re.compile(r'(?:src|href)\s*=\s*["\']\s*(?:https?:)?//(?!wa\.me|www\.google\.com/maps|maps\.google)[^"\']+\.(?:js|css)(?:\?[^"\']*)?["\']'
                      r'|(?:src|href)\s*=\s*["\'](?:https?:)?//fonts\.(?:googleapis|gstatic)\.com'
                      r'|@import\s+url\(\s*["\']?(?:https?:)?//'
                      r'|(?:cdn\.jsdelivr\.net|code\.jquery\.com|cdn\.datatables\.net|cdnjs\.cloudflare\.com|unpkg\.com)',
                      re.IGNORECASE)
# البريد يُقرأ في برنامج المستلم لا في متصفح النظام، فيبقى خطه من Google Fonts
ALLOWED = {'apps/sales/templates/sales/email/invoice_email.html'}


class OfflineAssetsTests(SimpleTestCase):
    def files(self):
        base = pathlib.Path(settings.BASE_DIR)
        for pattern in ('apps/**/*.html', 'apps/**/*.py', 'static/css/**/*.css', 'static/js/**/*.js', 'templates/**/*.html'):
            for f in base.glob(pattern):
                rel = str(f.relative_to(base))
                if rel in ALLOWED or '/tests' in rel or f.name.startswith('tests'):
                    continue
                yield rel, f.read_text(encoding='utf-8', errors='ignore')

    def test_no_page_loads_a_library_or_font_from_outside(self):
        hits = [f'{rel}: {m.group(0)[:80]}' for rel, text in self.files() for m in EXTERNAL.finditer(text)]
        self.assertEqual(hits, [])

    def test_every_referenced_vendor_file_exists(self):
        static_root = pathlib.Path(settings.BASE_DIR) / 'static'
        missing = []
        for rel, text in self.files():
            for path in re.findall(r"""(?:static\s*\(?\s*['"]|url\(['"]?\.\./)(vendor/[^'"\s)]+)""", text):
                if not (static_root / path).is_file():
                    missing.append(f'{rel}: {path}')
        self.assertEqual(missing, [])
        # والملفات التي تشير إليها ملفات vendor نفسها (خطوط Font Awesome وCairo)
        for css in (static_root / 'vendor').rglob('*.css'):
            for url in re.findall(r"url\(['\"]?([^'\")]+)['\"]?\)", css.read_text(encoding='utf-8', errors='ignore')):
                if url.startswith('data:'):
                    continue
                target = (css.parent / url.split('?')[0].split('#')[0]).resolve()
                if not target.is_file():
                    missing.append(f'{css.relative_to(static_root)} → {url}')
        self.assertEqual(missing, [])
