"""
اختبار خطاب 2026-12-05 — ترقية Django 5.2 (KT-05): المنطقة الزمنية للمشترك كانت تُفعَّل بـpytz. Django 5 أوقف دعم pytz،
و`make_aware` صار يضع المنطقة بـreplace(tzinfo=...)، فمع pytz يأخذ التوقيت التاريخي LMT (+02:10 للخرطوم) بدل +02:00،
فيُحفظ كل وقت يُدخل في نموذج منحرفاً عشر دقائق. الآن zoneinfo. وكذلك الملفات الثابتة: STATICFILES_STORAGE أُزيل في 5.1
فيُتجاهل بصمت (بلا أسماء ببصمة ولا ضغط)؛ الآن STORAGES.
"""
import datetime

from django.conf import settings
from django.test import RequestFactory
from django.utils import timezone

from apps.core.middleware import TimezoneMiddleware
from apps.core.test_utils import TenantTestCase


class TenantTimezoneTests(TenantTestCase):
    def test_tenant_timezone_has_no_lmt_offset(self):
        self.tenant.timezone = 'Africa/Khartoum'
        seen = {}

        def view(request):
            aware = timezone.make_aware(datetime.datetime(2026, 12, 5, 10, 0))
            seen['offset'] = aware.utcoffset()
            seen['local'] = timezone.localtime(aware).strftime('%H:%M')
            return None

        request = RequestFactory().get('/')
        request.tenant = self.tenant
        TimezoneMiddleware(view)(request)
        timezone.deactivate()
        self.assertEqual(seen['offset'], datetime.timedelta(hours=2))
        self.assertEqual(seen['local'], '10:00')

    def test_static_files_use_the_hashed_compressed_storage(self):
        backend = settings.STORAGES['staticfiles']['BACKEND']
        self.assertEqual(backend, 'whitenoise.storage.CompressedManifestStaticFilesStorage')
