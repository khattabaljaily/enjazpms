"""
اختبار خطاب، الجولة الثالثة (بقية KT-39: التباين): النص الثانوي (--text-tertiary) على خلفية رؤوس الجداول
(--bg-tertiary) كان 4.39 في الوضع الفاتح و4.04 في الداكن، وروابط القائمة الفرعية في الداكن 3.07، وعناوين مجموعاتها
1.93 بخط 9px. الحد المطلوب 4.5. فحص ساكن لقيم الألوان؛ والقياس الحي في مسح الواجهات. فشل قبل الإصلاح.
"""
import pathlib
import re

from django.conf import settings
from django.test import SimpleTestCase


def _lum(hexcolor):
    h = hexcolor.lstrip('#')
    c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def ratio(a, b):
    x, y = sorted((_lum(a), _lum(b)), reverse=True)
    return (x + 0.05) / (y + 0.05)


class ContrastTests(SimpleTestCase):
    def css(self, name):
        return (pathlib.Path(settings.BASE_DIR) / 'static/css' / name).read_text(encoding='utf-8')

    def test_secondary_text_readable_on_every_surface(self):
        css = self.css('main.css')
        tert = re.findall(r'--text-tertiary:\s*(#[0-9a-fA-F]{6})', css)
        bg3 = re.findall(r'--bg-tertiary:\s*(#[0-9a-fA-F]{6})', css)
        bg2 = re.findall(r'--bg-secondary:\s*(#[0-9a-fA-F]{6})', css)
        surf = re.findall(r'--surface:\s*(#[0-9a-fA-F]{6})', css)
        self.assertGreaterEqual(len(tert), 2)
        for i in range(2):  # 0 = الفاتح، 1 = الداكن
            for bg in (bg3[i], bg2[i], surf[i]):
                self.assertGreaterEqual(ratio(tert[i], bg), 4.5, (i, tert[i], bg))

    def test_dark_sidebar_submenu_uses_readable_color(self):
        css = self.css('layout.css')
        self.assertRegex(css, r'\[data-theme="dark"\] \.nav-sublink \{\s*color: var\(--text-tertiary\)')
        self.assertRegex(css, r'\[data-theme="dark"\] \.nav-submenu-label \{\s*color: var\(--text-tertiary\)')
        label = re.search(r'\n\.nav-submenu-label \{([^}]*)\}', css).group(1)
        self.assertNotIn('opacity', label)
