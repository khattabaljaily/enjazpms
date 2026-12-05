"""
اختبار خطاب 2026-12-05 — KT-43 (enjazims KT-45): أرقام هندية (٠١٢) في «عن النظام» ودليل الاستيراد والاشتراك
والشروط وإعدادات المتجر، وغربية (0123) في بقية النظام. التوحيد على الغربية. فشل قبل الإصلاح.
"""
import pathlib
import re

from django.conf import settings
from django.test import SimpleTestCase


class DigitsConsistencyTests(SimpleTestCase):
    def test_templates_use_western_digits(self):
        base = pathlib.Path(settings.BASE_DIR) / 'apps'
        hits = [f'{f.relative_to(base)}: {m.group(0)}' for f in base.rglob('*.html')
                for m in re.finditer(r'.{0,12}[٠-٩]+', f.read_text(encoding='utf-8'))]
        self.assertEqual(hits, [])
