"""
اختبار خطاب 2026-12-05 — KT-39: على الجوال نص أصغر من 12px وأهداف لمس أصغر من 36px (أزرار الشريط العلوي 28px).
فحص ساكن للقواعد المشتركة؛ والقياس الحي: qa/pw_small_mobile.py (عشر صفحات: النص الصغير 417←20،
والأهداف الصغيرة 429←21). فشل قبل الإصلاح.
"""
import pathlib
import re

from django.conf import settings
from django.test import SimpleTestCase


class MobileMinimumSizesTests(SimpleTestCase):
    def test_shared_mobile_minimums(self):
        css = (pathlib.Path(settings.BASE_DIR) / 'static/css/components.css').read_text(encoding='utf-8')
        self.assertRegex(css, r'\.navbar-icon-btn\s*\{\s*min-width:\s*40px')
        self.assertRegex(css, r'\.cx-invoice-card-meta-label[^{]*\{\s*font-size:\s*12px')

    def test_round3_sweep_minimums(self):
        """الجولة الثالثة: أزرار رؤوس اللوحات العائمة 27-30px وعناوين البطاقات وخلايا الجداول أقل من 12px. فشل قبل الإصلاح."""
        css = (pathlib.Path(settings.BASE_DIR) / 'static/css/components.css').read_text(encoding='utf-8')
        self.assertRegex(css, r'\.ai-header-btn, \.help-header-btn, \.training-header-btn[^{]*\{\s*min-width:\s*40px')
        self.assertRegex(css, r'\.cx-expense-card-meta-label[^{]*table tbody td[^{]*\{\s*font-size:\s*12px')
