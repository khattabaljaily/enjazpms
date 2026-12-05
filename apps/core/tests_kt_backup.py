"""
اختبار خطاب 2026-12-05 — KT-31 (enjazims KT-32): نسخة المشترك الاحتياطية كانت تسقط أجزاء الثانية من كل وقت
(04:55:38.123456 ← 04:55:38)، والاسترجاع يعيد سجل النشاط إلى لحظة النسخة فتختفي منه أفعال ما بعدها.
فشل قبل الإصلاح.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from apps.core.backup_service import create_backup, restore_backup
from apps.core.models import ActivityLog
from apps.core.test_utils import TenantTestCase, make_customer


class TenantBackupFidelityTests(TenantTestCase):
    def test_restore_keeps_microseconds_and_the_activity_log(self):
        customer = make_customer(self.tenant, name='عميل النسخة')
        stamp = customer.created_at
        self.assertNotEqual(stamp.microsecond, 0, 'شرط التجربة: وقت بأجزاء ثانية')
        before_log = ActivityLog.objects.create(tenant=self.tenant, user=self.user, action='create',
                                                description='فعل قبل النسخة')
        with TemporaryDirectory() as directory, patch('apps.core.backup_service.BACKUP_ROOT', Path(directory)):
            backup = create_backup(self.tenant, backup_type='manual')
            self.assertEqual(backup.status, 'completed')
            after_log = ActivityLog.objects.create(tenant=self.tenant, user=self.user, action='delete',
                                                   description='فعل بعد النسخة يجب أن يبقى في السجل')
            ok, message = restore_backup(backup.id)
        self.assertTrue(ok, message)
        customer.refresh_from_db()
        self.assertEqual(customer.created_at, stamp, 'الوقت يعود كما كان بأجزاء الثانية')
        self.assertTrue(ActivityLog.objects.filter(pk=before_log.pk).exists())
        self.assertTrue(ActivityLog.objects.filter(pk=after_log.pk).exists(), 'سجل النشاط لا يعود إلى لحظة النسخة')
        self.assertTrue(ActivityLog.objects.filter(tenant=self.tenant, description__startswith='استرجاع نسخة').exists())
