"""
اختبار خطاب 2026-12-05 — KT-34: ست قوائم (دفعات العملاء والموردين، والسلف، والرواتب، والحوافز، ووحدات القياس)
تُخفي جدولها على الجوال والتابلت (≤768px) بقاعدة في ملف CSS مشترك، ولا بديل لها، فلا تظهر بياناتها إطلاقاً.

فحص دائم: كل قالب قائمة يحمّل ملف CSS يخفي `.cx-table-wrap` أو جدوله بالمعرّف على الشاشة الصغيرة يجب أن يقدّم
بديلاً ظاهراً: جدولاً مكدّساً (cx-table-wrap--stack) أو حاوية بطاقات للجوال. فشل قبل الإصلاح.
والتحقق الحي في المتصفح (390 و768 و1366): qa/hidden_data.py.
"""
import pathlib
import re

from django.conf import settings
from django.test import SimpleTestCase

BASE = pathlib.Path(settings.BASE_DIR)
CARD_CONTAINER = re.compile(r'mobile-card-list|CardsMobile|cards-mobile|mobile-cards|cx-table-wrap--stack')


def mobile_hidden_rules(css_text):
    """المحددات التي تُخفى داخل @media (max-width: ≤768px)."""
    hidden = set()
    for m in re.finditer(r'@media\s*\(max-width:\s*(\d+)px\)\s*\{', css_text):
        if int(m.group(1)) > 768:
            continue
        depth, i = 1, m.end()
        while depth and i < len(css_text):
            depth += {'{': 1, '}': -1}.get(css_text[i], 0)
            i += 1
        block = css_text[m.end():i]
        for sel, body in re.findall(r'([^{}]+)\{([^{}]*)\}', block):
            if re.search(r'display\s*:\s*none\s*!important', body):
                hidden.update(s.strip() for s in sel.split(','))
    return hidden


class MobileListsShowTheirDataTests(SimpleTestCase):
    def test_every_list_hidden_on_mobile_has_a_visible_alternative(self):
        problems = []
        for tpl in sorted((BASE / 'apps').rglob('templates/**/*.html')):
            text = tpl.read_text(encoding='utf-8')
            if 'cx-table-wrap' not in text and '<table' not in text:
                continue
            css_text = ''
            for href in re.findall(r"static\s+'(css/[^']+\.css)'", text):
                f = BASE / 'static' / href
                if f.is_file():
                    css_text += f.read_text(encoding='utf-8')
            css_text += ''.join(re.findall(r'<style>(.*?)</style>', text, re.S))
            hidden = mobile_hidden_rules(css_text)
            hides_wrap = '.cx-table-wrap' in hidden and re.search(r'class="[^"]*\bcx-table-wrap\b', text)
            hides_ids = [s for s in hidden if s.startswith('#') and re.search(r'id="%s"' % re.escape(s[1:]), text)
                         and s[1:].lower().endswith('table')]
            if (hides_wrap or hides_ids) and not CARD_CONTAINER.search(text):
                problems.append(f'{tpl.relative_to(BASE)}: {"cx-table-wrap" if hides_wrap else hides_ids}')
        self.assertEqual(problems, [], 'قوائم تُخفى على الجوال بلا بديل')

    def test_stack_labels_script_is_loaded_everywhere(self):
        base = (BASE / 'apps/core/templates/base.html').read_text(encoding='utf-8')
        self.assertIn("js/stack_tables.js", base)
        self.assertTrue((BASE / 'static/js/stack_tables.js').is_file())


class RecipesCardLabelsTests(SimpleTestCase):
    """KT-41: بطاقة «وصفات التصنيع» على الجوال كانت قيماً بلا عناوين (1، ITM-00005، 0، 0.00، نشط)."""

    def test_bom_list_uses_labelled_stacked_cards(self):
        path = BASE / 'apps/items/templates/items/bom_list.html'
        if not path.exists():
            self.skipTest('لا وصفات تصنيع في هذا النظام')
        self.assertIn('cx-table-wrap--stack', path.read_text(encoding='utf-8'))
