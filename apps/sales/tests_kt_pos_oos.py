"""
اختبار خطاب 2026-12-05 — KT-44 (enjazims KT-46): في نقطة البيع كانت «نفد المخزون» تُطبع وسط البطاقة فوق اسم الصنف
فيتراكب النصان، وتتكرر «نفد» أسفل البطاقة. فحص ساكن (التحقق بالعين: لقطة الجوال). فشل قبل الإصلاح.
"""
import pathlib
import re

from django.conf import settings
from django.test import SimpleTestCase

BASE = pathlib.Path(settings.BASE_DIR)


class PosOutOfStockLabelTests(SimpleTestCase):
    def test_label_is_a_top_badge_not_centered_over_the_name(self):
        css = (BASE / 'static/css/pos.css').read_text(encoding='utf-8')
        block = re.search(r'\.pos-item-oos\s*\{([^}]*)\}', css).group(1)
        self.assertIn('align-items: flex-start', block)
        self.assertIn('.pos-item-oos-badge', css)

    def test_out_of_stock_is_not_repeated_in_the_quantity_badge(self):
        html = (BASE / 'apps/sales/templates/sales/pos.html').read_text(encoding='utf-8')
        self.assertNotIn("q <= 0 ? 'نفد'", html)
