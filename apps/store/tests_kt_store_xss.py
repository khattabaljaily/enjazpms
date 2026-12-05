"""
اختبار خطاب 2026-12-05 — ملاحظة جديدة في مرحلة الإصلاح: صفحات المتجر العام «غير متاح» و«قائمة الأسعار غير متاحة»
و«مغلق» تُبنى بنص f-string، فيُطبع فيها اسم المتجر ورقم واتساب ولون المتجر خاماً. من له إعدادات المتجر يكتب
اسماً فيه <script> فيُنفَّذ لكل زائر للمتجر العام (ولمالك النشاط إن فتحه وهو داخل النظام). فشل قبل الإصلاح.
"""
import pathlib
import re

from django.conf import settings
from django.test import Client
from django.urls import reverse

from apps.core.test_utils import TenantTestCase
from apps.store.models import StoreSettings

EVIL = '<script>window.KT_STORE=1</script>'


class StorePublicPagesEscapeTests(TenantTestCase):
    subscription_plan = 'pro'

    def make_store(self, **extra):
        defaults = dict(tenant=self.tenant, slug='kt-store', display_name=EVIL, is_enabled=False,
                        whatsapp='249"><script>alert(1)</script>')
        defaults.update(extra)
        StoreSettings.objects.filter(tenant=self.tenant).delete()   # المتجر الذي يُنشأ تلقائياً للمشترك
        return StoreSettings.objects.create(**defaults)

    def assertEscaped(self, resp):
        body = resp.content.decode()
        self.assertNotIn(EVIL, body)
        self.assertNotIn('<script>alert(1)', body)
        self.assertIn('&lt;script&gt;window.KT_STORE', body)

    def test_disabled_store_page_escapes_the_name(self):
        self.make_store()
        self.assertEscaped(Client().get(reverse('store:storefront', args=['kt-store'])))

    def test_price_list_disabled_page_escapes_the_name(self):
        self.make_store(is_enabled=True, show_price_list=False)
        self.assertEscaped(Client().get(reverse('store:price_list', args=['kt-store'])))

    def test_settings_keep_only_a_hex_color_and_whatsapp_digits(self):
        self.make_store(display_name='متجر')
        self.client.post(reverse('store:manage_settings'), {
            'display_name': 'متجر', 'accent_color': 'red}</style>', 'whatsapp': '+249 91-234"><b>'})
        store = StoreSettings.objects.get(tenant=self.tenant)
        self.assertRegex(store.accent_color, r'^#[0-9a-fA-F]{3,6}$')
        self.assertEqual(store.whatsapp, '24991234')

    def test_no_raw_store_value_in_string_built_html(self):
        source = (pathlib.Path(settings.BASE_DIR) / 'apps/store/views.py').read_text(encoding='utf-8')
        raw = re.findall(r'\{store\.(?:display_name|accent_color|whatsapp)\}|\+store\.whatsapp\+', source)
        self.assertEqual(raw, [])


class CartMissingItemIdTests(TenantTestCase):
    """KT-19: زائر يرسل إزالة/تحديث في السلة بلا معرّف صنف أو بمعرّف غير رقمي ⇒ كان 500، والآن 400."""
    subscription_plan = 'pro'

    def test_missing_or_bad_item_id_is_400_not_500(self):
        StoreSettings.objects.filter(tenant=self.tenant).delete()
        StoreSettings.objects.create(tenant=self.tenant, slug='kt-cart', display_name='متجر', is_enabled=True)
        anon = Client()
        anon.raise_request_exception = False
        for name in ('store:cart_remove', 'store:cart_update'):
            url = reverse(name, args=['kt-cart'])
            for data in ({}, {'item_id': 'abc'}, {'item_id': '-3'}, {'item_id': ''}):
                self.assertEqual(anon.post(url, data).status_code, 400, (name, data))
            self.assertEqual(anon.get(url).status_code, 405, 'الإرسال فقط (POST)')


class StoreCoverKeepsOtherSettingsTests(TenantTestCase):
    """المراجع الثاني (B10): صورة غلاف غير صالحة كانت تُسقط بقية تعديلات الإعدادات في الطلب نفسه."""
    subscription_plan = 'pro'

    def test_invalid_cover_still_saves_the_name(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        StoreSettings.objects.filter(tenant=self.tenant).delete()
        StoreSettings.objects.create(tenant=self.tenant, slug='kt-cover', display_name='قديم', is_enabled=True)
        self.client.post(reverse('store:manage_settings'), {
            'display_name': 'اسم جديد', 'cover_image': SimpleUploadedFile('x.jpg', b'<html>', 'image/jpeg')})
        store = StoreSettings.objects.get(tenant=self.tenant)
        self.assertEqual(store.display_name, 'اسم جديد')
        self.assertFalse(store.cover_image)
