"""
اختبار خطاب 2026-12-05 — KT-40: فتح رابط مخصص للإرسال فقط من المتصفح كان يعطي صفحة بيضاء (405 بلا محتوى)؛
وKT-42: `/sw.js` يُحوَّل لمدير المنصة (ولمشترك قيد الموافقة) فيفشل تسجيل عامل الخدمة. فشل قبل الإصلاح.
"""
from django.urls import reverse

from apps.accounts.models import User
from apps.core.test_utils import TenantTestCase


class MethodNotAllowedPageTests(TenantTestCase):
    def post_only_url(self):
        return reverse('customers:payments_create')   # @require_POST

    def test_browser_gets_a_designed_arabic_page(self):
        resp = self.client.get(self.post_only_url(), HTTP_ACCEPT='text/html')
        self.assertEqual(resp.status_code, 405)
        self.assertContains(resp, 'لا يمكن فتح هذا الرابط مباشرة', status_code=405)
        self.assertIn('POST', resp['Allow'])

    def test_ajax_gets_json(self):
        resp = self.client.get(self.post_only_url(), HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(resp.status_code, 405)
        self.assertFalse(resp.json()['success'])


class ServiceWorkerNotRedirectedTests(TenantTestCase):
    def test_platform_admin_gets_the_service_worker(self):
        root = User.objects.create_superuser(username='kt-root-sw', password='x12345678', email='r@kt.test')
        self.client.force_login(root)
        for path in ('/sw.js', '/manifest.json'):
            self.assertEqual(self.client.get(path).status_code, 200, path)

    def test_pending_tenant_user_gets_the_service_worker(self):
        self.tenant.is_approved = False
        self.tenant.save(update_fields=['is_approved'])
        for path in ('/sw.js', '/manifest.json'):
            self.assertEqual(self.client.get(path).status_code, 200, path)
