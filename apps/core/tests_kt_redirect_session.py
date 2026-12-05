"""
اختبار خطاب 2026-12-05 — KT-08: إعادة التوجيه المفتوحة عبر `next` في الدخول وصفحة الشروط؛
وKT-10: إعدادات الكوكي والجلسة في الإنتاج (كانت ثابتة على Secure=False والجلسة 30 يوماً تتجدد).
فشل قبل الإصلاح.
"""
from django.test import Client, override_settings
from django.urls import reverse

from apps.accounts.models import User
from apps.core.test_utils import TenantTestCase

HOSTILE_NEXT = ('https://evil.example/x', '//evil.example/x', '/\\evil.example/x', 'http:/evil.example',
                ' //evil.example', 'javascript:alert(1)')


class OpenRedirectTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.member = User.objects.create_user(username='kt-next', password='Next-Pass-9!', tenant=self.tenant)
        self.anon = Client()

    def login(self, nxt, **extra):
        return self.anon.post(reverse('accounts:login') + '?next=' + nxt,
                              {'username': 'kt-next', 'password': 'Next-Pass-9!', 'next': nxt}, **extra)

    def test_login_never_redirects_outside(self):
        for nxt in HOSTILE_NEXT:
            resp = self.login(nxt)
            self.assertEqual(resp.status_code, 302, nxt)
            self.assertNotIn('evil.example', resp['Location'], nxt)
            self.assertFalse(resp['Location'].startswith('javascript'), nxt)
            self.anon.logout()

    def test_login_json_never_returns_outside_url(self):
        for nxt in HOSTILE_NEXT:
            resp = self.login(nxt, HTTP_ACCEPT='application/json', HTTP_X_REQUESTED_WITH='XMLHttpRequest')
            self.assertEqual(resp.status_code, 200, nxt)
            self.assertNotIn('evil.example', resp.json()['redirect_url'], nxt)
            self.anon.logout()

    def test_internal_next_still_works(self):
        resp = self.login('/customers/')
        self.assertEqual(resp['Location'], '/customers/')

    def test_terms_acceptance_never_redirects_outside(self):
        for nxt in HOSTILE_NEXT:
            resp = self.client.post(reverse('core:terms_of_service'), {'next': nxt})
            self.assertEqual(resp.status_code, 302, nxt)
            self.assertNotIn('evil.example', resp['Location'], nxt)
            page = self.client.get(reverse('core:terms_of_service'), {'next': nxt})
            self.assertNotIn('evil.example', page.context['next'], nxt)


class ProductionSecuritySettingsTests(TenantTestCase):
    def test_production_values(self):
        from PROJECT.security_settings import security_settings
        prod = security_settings(False, lambda key, default=None: default)
        self.assertTrue(prod['SESSION_COOKIE_SECURE'])
        self.assertTrue(prod['CSRF_COOKIE_SECURE'])
        self.assertEqual(prod['SESSION_COOKIE_AGE'], 12 * 3600)
        self.assertFalse(prod['SESSION_SAVE_EVERY_REQUEST'])
        self.assertGreaterEqual(prod['SECURE_HSTS_SECONDS'], 31536000)
        dev = security_settings(True, lambda key, default=None: default)
        self.assertFalse(dev['SESSION_COOKIE_SECURE'], 'التطوير المحلي عبر http يبقى يعمل')

    def test_project_settings_use_them(self):
        # الإعدادات الفعلية للمشروع تُبنى من الدالة نفسها (لا قيمة ثابتة تتجاوزها)
        from django.conf import settings
        from PROJECT.security_settings import security_settings
        from PROJECT import settings as project_settings
        expected = security_settings(project_settings.DEBUG, project_settings.get_secret)
        for key in ('SESSION_COOKIE_AGE', 'SESSION_SAVE_EVERY_REQUEST'):
            self.assertEqual(getattr(project_settings, key), expected[key], key)
        source = open(project_settings.__file__, encoding='utf-8').read()
        self.assertNotIn('SESSION_COOKIE_SECURE = False', source)
        self.assertNotIn('CSRF_COOKIE_SECURE = False', source)

    @override_settings(SESSION_COOKIE_SECURE=True, CSRF_COOKIE_SECURE=True, SESSION_COOKIE_AGE=12 * 3600,
                       SESSION_SAVE_EVERY_REQUEST=False)
    def test_login_cookie_flags_in_production_mode(self):
        User.objects.create_user(username='kt-cookie', password='Cookie-Pass-9!', tenant=self.tenant)
        resp = Client().post(reverse('accounts:login'), {'username': 'kt-cookie', 'password': 'Cookie-Pass-9!',
                                                         'remember_me': 'on'}, secure=True)
        cookie = resp.cookies['sessionid']
        self.assertTrue(cookie['secure'])
        self.assertTrue(cookie['httponly'])
        self.assertEqual(int(cookie['max-age']), 12 * 3600)
