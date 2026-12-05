"""
اختبار خطاب 2026-12-05 — enjazims KT-34: شاشة «أجهزة الأوفلاين» تقول «سيرفر محلي». نصوص الواجهة بالعربية الفصحى:
«الخادم» لا «السيرفر» (قرار المالك). يُفحص النص الظاهر في القوالب، لا التعليقات البرمجية.
"""
import pathlib
import re

from django.conf import settings
from django.test import SimpleTestCase

COLLOQUIAL = re.compile(r'سيرفر|السيرفر')


def visible_template_text(text):
    text = re.sub(r'{#.*?#}|{%\s*comment\s*%}.*?{%\s*endcomment\s*%}|<!--.*?-->', ' ', text, flags=re.S)
    text = re.sub(r'<script\b.*?</script>|<style\b.*?</style>', ' ', text, flags=re.S | re.I)
    return text


class InterfaceWordingTests(SimpleTestCase):
    def test_no_colloquial_server_word_in_visible_text(self):
        base = pathlib.Path(settings.BASE_DIR) / 'apps'
        hits = []
        for tpl in base.rglob('templates/**/*.html'):
            for lineno, line in enumerate(visible_template_text(tpl.read_text(encoding='utf-8')).splitlines(), 1):
                if COLLOQUIAL.search(line):
                    hits.append(f'{tpl.relative_to(base)}: {line.strip()[:80]}')
        self.assertEqual(hits, [])
