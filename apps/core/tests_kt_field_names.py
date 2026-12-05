"""
اختبار خطاب 2026-12-05 — KT-38 (enjazims KT-40): 49 من 50 حقلاً في ثماني شاشات بلا اسم برمجي (label for أو
aria-label)، فلا يعلن قارئ الشاشة اسم الحقل. static/js/form_labels.js يعطي كل حقل اسمه في كل الصفحات؛
والتحقق الحي: qa/pw_labels.py (0 حقل بلا اسم بعد الإصلاح). هنا فحص ساكن أن السكربت محمّل في كل الصفحات.
"""
import pathlib

from django.conf import settings
from django.test import SimpleTestCase

BASE = pathlib.Path(settings.BASE_DIR)


class FieldNamesTests(SimpleTestCase):
    def test_field_naming_script_is_loaded_on_every_page(self):
        self.assertIn('js/form_labels.js', (BASE / 'apps/core/templates/base.html').read_text(encoding='utf-8'))
        script = (BASE / 'static/js/form_labels.js').read_text(encoding='utf-8')
        for step in ('htmlFor', 'aria-label', 'placeholder', 'MutationObserver'):
            self.assertIn(step, script)

    def test_invoice_discount_value_has_a_name(self):
        html = (BASE / 'apps/sales/templates/sales/invoice_form.html').read_text(encoding='utf-8')
        self.assertIn('id="discountValue" name="invoice_discount_value" aria-label=', html)
