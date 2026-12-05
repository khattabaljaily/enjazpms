"""
اختبار خطاب 2026-12-05 — KT-35: الأزرار العائمة (المساعد الذكي، والمساعدة، ودليل الاستخدام) ثابتة فوق المحتوى بلا
مساحة محجوزة: على الحاسوب يقع زر المساعدة فوق آخر بند في القائمة الجانبية حتى بعد تمريرها إلى النهاية؛ وزران
بأيقونة «؟» نفسها بمعنيين مختلفين. فحص ساكن هنا؛ والتحقق الحي (لا زر عائم يتداخل مع عنصر تفاعلي عند نهاية الصفحة
والقائمة الجانبية، بثلاثة مقاسات): qa/pw_fab_cover.py. فشل قبل الإصلاح.
"""
import pathlib
import re

from django.conf import settings
from django.test import SimpleTestCase

BASE = pathlib.Path(settings.BASE_DIR)


class FloatingButtonsTests(SimpleTestCase):
    def test_content_and_sidebar_reserve_room_for_the_floating_buttons(self):
        css = (BASE / 'static/css/components.css').read_text(encoding='utf-8')
        self.assertRegex(css, r'main \.content\s*\{\s*padding-bottom:\s*(9[6-9]|1\d\d)px')
        self.assertRegex(css, r'\.sidebar\s*\{\s*padding-bottom:\s*(9[6-9]|1\d\d)px')

    def test_help_and_user_guide_have_different_icons(self):
        icon = lambda name: re.search(r'<button id="%s"[^>]*>\s*<i class="([^"]+)"' % name, (
            BASE / f'apps/core/templates/components/{"help_widget" if name == "help-fab" else "training_panel"}.html'
        ).read_text(encoding='utf-8')).group(1)
        self.assertNotEqual(icon('help-fab').split()[-1], icon('training-fab').split()[-1])
