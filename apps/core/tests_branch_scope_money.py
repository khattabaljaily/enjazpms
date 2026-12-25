"""
عزل الفروع في الشاشات المالية التي أبلغت عنها أداة check_branch_scoping: الحسابات البنكية، تحويلات الفروع،
المصروفات، المشتريات، الموردون ودفعاتهم. مستخدم الفرع لا يرى اسم سجل ولا مبلغاً من فرع آخر.
"""
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.conf import settings
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.core.models import Branch, TenantCapabilities
from apps.core.test_utils import TenantTestCase, make_bank_account, make_stock, make_supplier, make_treasury
from apps.expenses.models import Expense, ExpenseCategory
from apps.purchases.models import SupplierLedger

PLAIN_STATIC = {**settings.STORAGES,
                'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}}
DT = {'draw': 1, 'start': 0, 'length': 100}


@override_settings(STORAGES=PLAIN_STATIC)
class BranchMoneyScopeTests(TenantTestCase):
    version_type = 'multi_branch'
    subscription_plan = 'enterprise'

    PAGES = (
        ('bank_accounts:list', {}), ('bank_accounts:table_api', DT), ('branch_transfers:create', {}),
        ('expenses:list', {}), ('expenses:table_api', DT), ('purchases:order_create', {}),
        ('suppliers:table_api', DT),   # صفحة القائمة نفسها بلا سجلات: جدولها من هذا المسار
        ('suppliers:payments', {}), ('suppliers:payments_api', DT),
    )

    def setUp(self):
        super().setUp()
        TenantCapabilities.objects.update_or_create(
            tenant=self.tenant,
            defaults={f.name: True for f in TenantCapabilities._meta.get_fields()
                      if getattr(f, 'name', '').startswith('has_')})
        self.sides = {'ZZA_': self._side('ZZA_', '111'), 'ZZB_': self._side('ZZB_', '777')}

    def _side(self, tag, amount):
        today = timezone.localdate()
        branch = Branch.objects.create(tenant=self.tenant, name=f'فرع-{tag.lower()}')
        make_stock(self.tenant, name=f'{tag}مخزن', branch=branch)
        make_bank_account(self.tenant, name=f'{tag}بنك', branch=branch)
        treasury = make_treasury(self.tenant, name=f'{tag}خزينة', branch=branch, current_balance='1000')
        supplier = make_supplier(self.tenant, name=f'{tag}مورد', branch=branch)
        SupplierLedger.objects.create(
            tenant=self.tenant, supplier=supplier, entry_type='payment', amount=-Decimal(amount), entry_date=today,
            reference_type='supplier_payment_cash', notes=f'{tag}دفعة')
        Expense.unscoped.create(
            tenant=self.tenant, branch=branch, category=ExpenseCategory.objects.create(tenant=self.tenant, name=tag.lower()),
            description=f'{tag}مصروف', amount=Decimal('5'), expense_date=today, treasury=treasury)
        return User.objects.create_user(username=f'u-{tag.lower()}', password='x12345678', tenant=self.tenant,
                                        branch=branch, is_branch_supervisor=True)

    def _leaks(self, user, foreign):
        self.client.force_login(user)
        out = []
        for name, params in self.PAGES:
            r = self.client.get(reverse(name), params)
            self.assertEqual(r.status_code, 200, name)
            # JSON يهرّب الحروف العربية، والعلامة لاتينية فتظهر كما هي.
            if foreign in r.content.decode():
                out.append(name)
        return out

    def test_branch_user_never_sees_the_other_branch(self):
        self.assertEqual(self._leaks(self.sides['ZZA_'], 'ZZB_'), [])
        self.assertEqual(self._leaks(self.sides['ZZB_'], 'ZZA_'), [])

    def test_branch_user_sees_own_records(self):
        """ضمان أن الصفحات مملوءة فعلاً، فلا ينجح الاختبار السابق على صفحات فارغة."""
        self.assertEqual(set(self._leaks(self.sides['ZZA_'], 'ZZA_')), {n for n, _ in self.PAGES})

    def test_supplier_payment_totals_are_per_branch(self):
        for tag, amount in (('ZZA_', '111'), ('ZZB_', '777')):
            self.client.force_login(self.sides[tag])
            stats = self.client.get(reverse('suppliers:payments')).context['stats']
            self.assertEqual((stats['total'], stats['total_amount'], stats['cash_amount']),
                             (1, Decimal(amount), Decimal(amount)))

    def test_the_check_catches_a_real_leak(self):
        with mock.patch('apps.suppliers.views._scope_payment_ledger', lambda qs, request: qs):
            self.assertIn('suppliers:payments_api', self._leaks(self.sides['ZZA_'], 'ZZB_'))


class BranchScopingToolTests(SimpleTestCase):
    def test_strict_check_is_clean(self):
        """نفس فحص GitHub، ليظهر هنا قبل الرفع."""
        out = StringIO()
        try:
            call_command('check_branch_scoping', '--strict', stdout=out)
        except SystemExit:
            self.fail(out.getvalue())
