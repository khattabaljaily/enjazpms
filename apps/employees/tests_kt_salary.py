"""
اختبار خطاب 2026-12-05 — الرواتب: لا كشفان لفترة واحدة، ولا دفع ولا إلغاء مرتين، ولا قيم سالبة أو نصية.

أُعيدت كلها حية: كشف راتب واحد (700) دُفع 6 مرات متزامنة فنقصت الخزينة 4200، وكشف ثانٍ لشهر دُفع
راتبه أُنشئ ودُفع أيضاً، وراتب أساسي «-1000» حُفظ كما هو و«abc» حُفظ صفراً بصمت.
"""
import json
import threading
from decimal import Decimal

from django.db import connection
from django.test import TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.core.models import BusinessType, Tenant
from apps.core.test_utils import TenantTestCase, make_employee
from apps.employees.models import EmployeeSalaryPayment
from apps.treasury.models import Treasury
from apps.employees.services import create_salary_payment


def fund(treasury, amount):
    Treasury.objects.filter(pk=treasury.pk).update(current_balance=Decimal(amount))


class SalaryGuardTests(TenantTestCase):
    subscription_plan = 'pro'

    def setUp(self):
        super().setUp()
        self.emp = make_employee(self.tenant, name='موظف الحرس', base_salary='1000')
        self.treasury = self.default_treasury
        fund(self.treasury, '10000')

    def create(self, start='2026-12-01', end='2026-12-31', base='1000'):
        return self.client.post(reverse('employees:salary_create'), json.dumps({
            'employee': self.emp.pk, 'base_salary': base, 'period_start': start, 'period_end': end,
            'payment_method': 'cash', 'treasury': self.treasury.pk}), content_type='application/json')

    def balance(self):
        return Treasury.objects.get(pk=self.treasury.pk).current_balance

    def test_second_salary_for_same_or_overlapping_period_refused(self):
        self.assertEqual(self.create().status_code, 200)
        for start, end in (('2026-12-01', '2026-12-31'), ('2026-12-15', '2027-01-15'), ('2026-11-20', '2026-12-02')):
            resp = self.create(start, end)
            self.assertEqual(resp.status_code, 400, f'{start}..{end}')
            self.assertIn('متداخلة', resp.json()['message'])
        self.assertEqual(EmployeeSalaryPayment.objects.filter(employee=self.emp).count(), 1)

    def test_next_month_and_replacement_after_cancel_are_allowed(self):
        self.assertEqual(self.create().status_code, 200)
        self.assertEqual(self.create('2027-01-01', '2027-01-31').status_code, 200)
        first = EmployeeSalaryPayment.objects.filter(employee=self.emp).order_by('pk').first()
        first.cancel()
        self.assertEqual(self.create('2026-12-01', '2026-12-31').status_code, 200)

    def test_end_before_start_and_bad_dates_refused(self):
        self.assertEqual(self.create('2026-12-31', '2026-12-01').status_code, 400)
        self.assertEqual(self.create('2026-13-45', '2026-12-31').status_code, 400)

    def test_negative_nan_and_text_salary_refused_everywhere(self):
        for bad in ('-1000', 'abc', 'NaN', '1e20'):
            self.assertEqual(self.create(base=bad).status_code, 400, bad)
            resp = self.client.post(reverse('employees:create'), json.dumps({'name': f'م {bad}', 'base_salary': bad}),
                                    content_type='application/json')
            self.assertEqual(resp.status_code, 400, bad)
        self.assertEqual(EmployeeSalaryPayment.objects.filter(employee=self.emp).count(), 0)
        resp = self.client.post(reverse('employees:update', args=[self.emp.pk]), json.dumps(
            {'name': 'موظف الحرس', 'base_salary': '-5'}), content_type='application/json')
        self.assertEqual(resp.status_code, 400)
        self.emp.refresh_from_db()
        self.assertEqual(self.emp.base_salary, Decimal('1000.00'))

    def test_paid_salary_cannot_be_paid_or_cancelled_twice(self):
        self.create()
        sp = EmployeeSalaryPayment.objects.get(employee=self.emp)
        before = self.balance()
        self.assertEqual(self.client.post(reverse('employees:salary_pay', args=[sp.pk])).status_code, 200)
        self.assertEqual(self.balance(), before - 1000)
        self.assertEqual(self.client.post(reverse('employees:salary_pay', args=[sp.pk])).status_code, 400)
        self.assertEqual(self.balance(), before - 1000)
        self.assertEqual(self.client.post(reverse('employees:salary_cancel', args=[sp.pk])).status_code, 200)
        self.assertEqual(self.balance(), before)
        self.assertEqual(self.client.post(reverse('employees:salary_cancel', args=[sp.pk])).status_code, 400)
        self.assertEqual(self.balance(), before, 'الإلغاء الثاني لا يعيد المال مرة أخرى')


class SalaryConcurrencyTests(TransactionTestCase):
    """ست جلسات متزامنة فعلاً (اتصال وقاعدة لكل خيط) على الكشف نفسه."""

    def setUp(self):
        bt = BusinessType.objects.create(name='kt-sal', name_ar='نشاط', slug='bt-kt-sal')
        self.tenant = Tenant.objects.create(
            name='Tenant salary conc', business_type=bt, subscription_plan='pro', version_type='single_store',
            currency='SDG', hard_currency_mode=False, terms_version='x', terms_accepted_at=timezone.now())
        self.user = User.objects.create_user(username='sal-conc', password='x12345678', tenant=self.tenant,
                                             is_tenant_admin=True)
        self.emp = make_employee(self.tenant, name='موظف التزامن', base_salary='700')
        self.treasury = Treasury.objects.filter(tenant=self.tenant, is_system_default=True).first()
        fund(self.treasury, '10000')
        self.sp = create_salary_payment(
            self.tenant, self.emp, '2027-03-01', '2027-03-31', '700', 'cash', treasury=self.treasury, user=self.user)

    def run_concurrently(self, fn, n=6):
        barrier, results = threading.Barrier(n), []

        def work():
            try:
                barrier.wait(timeout=10)
                fresh = EmployeeSalaryPayment.objects.get(pk=self.sp.pk)
                fn(fresh)
                results.append('ok')
            except ValueError:
                results.append('refused')
            except Exception as exc:  # noqa: BLE001
                results.append(f'error:{type(exc).__name__}')
            finally:
                connection.close()
        threads = [threading.Thread(target=work) for _ in range(n)]
        [t.start() for t in threads]
        [t.join(timeout=30) for t in threads]
        return results

    def balance(self):
        return Treasury.objects.get(pk=self.treasury.pk).current_balance

    def test_six_simultaneous_payments_pay_once(self):
        results = self.run_concurrently(lambda sp: sp.pay())
        self.assertEqual(results.count('ok'), 1, results)
        self.assertEqual(self.balance(), Decimal('9300.00'), 'يُصرف الراتب مرة واحدة فقط')

    def test_six_simultaneous_cancels_refund_once(self):
        self.sp.pay()
        self.assertEqual(self.balance(), Decimal('9300.00'))
        results = self.run_concurrently(lambda sp: sp.cancel())
        self.assertEqual(results.count('ok'), 1, results)
        self.assertEqual(self.balance(), Decimal('10000.00'), 'يُعاد المال مرة واحدة فقط')
