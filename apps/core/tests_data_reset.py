"""
تصفير بيانات مشترك من لوحة السوبريوزر: اكتمال التصنيف، العزل بين المشتركين، بقاء الأساسيات
والمستخدمين والصلاحيات، الحماية (سوبريوزر + تأكيد + كلمة مرور)، والنسخة الاحتياطية التلقائية.
"""
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.apps import apps as django_apps
from django.conf import settings
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import PermissionGroup, User
from apps.core import backup_service, data_reset
from apps.core.models import Tenant, TenantBackup
from apps.core.test_utils import TenantTestCase, make_customer, make_treasury, make_supplier, make_item
from apps.customers.models import Customer
from apps.expenses.models import Expense, ExpenseCategory
from apps.items.models import Item
from apps.treasury.models import Treasury


class DataResetTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        p = mock.patch.object(backup_service, 'BACKUP_ROOT', Path(self._tmp.name) / 'backups')
        p.start()
        self.addCleanup(p.stop)

        self.other = Tenant.objects.create(
            name='مشترك آخر', business_type=self.tenant.business_type, subscription_plan='pro',
            version_type=self.tenant.version_type, terms_version=settings.TERMS_VERSION,
            terms_accepted_at=timezone.now())
        self.root = User.objects.create_superuser(username='root-reset', password='rootpass1')

    def _expense(self, tenant, treasury):
        cat = ExpenseCategory.objects.create(tenant=tenant, name='تشغيل')
        return Expense.objects.create(
            tenant=tenant, category=cat, description='مصروف', amount=Decimal('5'),
            expense_date=date(2026, 9, 13), payment_method=Expense.PAYMENT_CASH, treasury=treasury)

    # ── اكتمال التصنيف: موديل جديد بلا تصنيف يُفشل الاختبار ──
    def test_every_tenant_model_is_classified(self):
        classified = set(data_reset.KEPT_MODELS) | set(data_reset.CHILD_MODELS)
        for g in data_reset.GROUPS.values():
            classified |= set(g.get('models', []))
            classified |= {m for m, _ in g.get('targets', [])}
        missing = []
        for m in django_apps.get_models():
            if any(f.name == 'tenant' for f in m._meta.fields) and m._meta.label not in classified:
                missing.append(m._meta.label)
        self.assertEqual(missing, [], 'موديلات لها tenant ولم تُصنَّف في data_reset.py')

    def test_all_labels_resolve(self):
        for g in data_reset.GROUPS.values():
            for label in list(g.get('models', [])) + [m for m, _ in g.get('targets', [])] + g.get('raw_tenant_id', []):
                django_apps.get_model(label)

    # ── السلوك ──
    def test_reset_clears_operations_keeps_basics_and_users(self):
        cust = make_customer(self.tenant, name='عميل', opening_balance=Decimal('50'))
        item = make_item(self.tenant)
        tr = make_treasury(self.tenant, current_balance='300')
        self._expense(self.tenant, tr)
        groups_before = PermissionGroup.objects.filter(tenant=self.tenant).count()
        users_before = User.objects.filter(tenant=self.tenant).count()

        out = data_reset.reset_tenant_data(self.tenant, ['expenses', 'party_balances', 'treasury_bal'])

        self.assertEqual(Expense.objects.filter(tenant=self.tenant).count(), 0)
        self.assertTrue(Customer.objects.filter(pk=cust.pk).exists())
        cust.refresh_from_db()
        self.assertEqual(cust.opening_balance, Decimal('0'))
        tr.refresh_from_db()
        self.assertEqual(tr.current_balance, Decimal('0'))
        self.assertTrue(Item.objects.filter(pk=item.pk).exists())
        self.assertTrue(ExpenseCategory.objects.filter(tenant=self.tenant).exists())
        self.assertEqual(User.objects.filter(tenant=self.tenant).count(), users_before)
        self.assertEqual(PermissionGroup.objects.filter(tenant=self.tenant).count(), groups_before)
        self.assertIsNotNone(out['backup_id'])

    def test_unselected_items_are_untouched(self):
        tr = make_treasury(self.tenant, current_balance='300')
        self._expense(self.tenant, tr)
        data_reset.reset_tenant_data(self.tenant, ['treasury_bal'])
        self.assertEqual(Expense.objects.filter(tenant=self.tenant).count(), 1)

    def test_other_tenant_is_never_touched(self):
        tr = make_treasury(self.other, current_balance='900')
        self._expense(self.other, tr)
        make_customer(self.other, name='عميل-آخر', opening_balance=Decimal('70'))
        data_reset.reset_tenant_data(self.tenant, list(data_reset.GROUPS))
        self.assertEqual(Expense.objects.filter(tenant=self.other).count(), 1)
        tr.refresh_from_db()
        self.assertEqual(tr.current_balance, Decimal('900'))
        self.assertEqual(Customer.objects.get(tenant=self.other).opening_balance, Decimal('70'))

    def test_empty_or_unknown_selection_rejected(self):
        with self.assertRaises(ValueError):
            data_reset.reset_tenant_data(self.tenant, [])
        with self.assertRaises(ValueError):
            data_reset.reset_tenant_data(self.tenant, ['nope'])

    def test_failure_rolls_everything_back(self):
        tr = make_treasury(self.tenant, current_balance='300')
        self._expense(self.tenant, tr)
        real = data_reset._qs

        def boom(label, tenant):
            if label == 'expenses.Expense':
                raise RuntimeError('boom')
            return real(label, tenant)
        with mock.patch.object(data_reset, '_qs', boom):
            with self.assertRaises(RuntimeError):
                data_reset.reset_tenant_data(self.tenant, ['treasury_bal', 'expenses'])
        tr.refresh_from_db()
        self.assertEqual(tr.current_balance, Decimal('300'))

    def test_backup_is_taken_before_reset(self):
        data_reset.reset_tenant_data(self.tenant, ['expenses'])
        self.assertTrue(TenantBackup.objects.filter(
            tenant=self.tenant, backup_type='pre_restore', status='completed').exists())

    # ── الحماية ──
    def _post(self, client, **body):
        import json
        return client.post(reverse('core:admin_data_reset_api', args=[self.tenant.slug]),
                           data=json.dumps(body), content_type='application/json')

    def test_tenant_admin_cannot_reset(self):
        r = self._post(self.client, selection=['expenses'], confirm=self.tenant.slug, password='secret123')
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.client.get(reverse('core:admin_data_reset', args=[self.tenant.slug])).status_code, 302)

    def test_superuser_needs_confirm_and_password(self):
        self.client.force_login(self.root)
        self.assertEqual(self._post(self.client, selection=['expenses'], confirm='x', password='rootpass1').status_code, 400)
        self.assertEqual(self._post(self.client, selection=['expenses'], confirm=self.tenant.slug, password='bad').status_code, 400)
        self.assertEqual(self._post(self.client, selection=[], confirm=self.tenant.slug, password='rootpass1').status_code, 400)

    @override_settings(STORAGES={**settings.STORAGES, 'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}})
    def test_superuser_success_and_page_renders(self):
        self.client.force_login(self.root)
        tr = make_treasury(self.tenant, current_balance='10')
        self._expense(self.tenant, tr)
        page = self.client.get(reverse('core:admin_data_reset', args=[self.tenant.slug]))
        self.assertEqual(page.status_code, 200)
        r = self._post(self.client, selection=['expenses'], confirm=self.tenant.slug, password='rootpass1')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(Expense.objects.filter(tenant=self.tenant).count(), 0)
        from apps.core.models import ActivityLog
        self.assertTrue(ActivityLog.objects.filter(tenant=self.tenant, model_name='DataReset').exists())
