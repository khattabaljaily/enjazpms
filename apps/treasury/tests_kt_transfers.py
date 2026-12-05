"""
اختبار خطاب 2026-12-05 — التحويل بين الخزائن والحسابات البنكية لا يخلق مالاً.

كان الخادم يأخذ «المبلغ الواصل» من الطلب كما هو: تحويل 10 بالعملة نفسها مع مبلغ واصل 1000
ينقص المصدر 10 ويزيد الوجهة 1000. فشل قبل الإصلاح ونجح بعده.
"""
import json
from decimal import Decimal

from django.urls import reverse

from apps.core.test_utils import TenantTestCase, make_bank_account, make_treasury


class TreasuryTransferGuardTests(TenantTestCase):
    subscription_plan = 'pro'

    def setUp(self):
        super().setUp()
        self.a = make_treasury(self.tenant, name='خزينة أ', current_balance='1000')
        self.b = make_treasury(self.tenant, name='خزينة ب', current_balance='0')
        self.hc = make_treasury(self.tenant, name='خزينة دولار', current_balance='0', is_hard_currency=True)

    def transfer(self, src, dst, amount, to_amount, rate='1', url='treasury:transfer_api'):
        return self.client.post(reverse(url), json.dumps({
            'from_treasury': src.pk, 'to_treasury': dst.pk, 'from_amount': str(amount), 'to_amount': str(to_amount),
            'exchange_rate': str(rate), 'transfer_date': '2026-12-05'}), content_type='application/json')

    def balances(self):
        return tuple(type(t).objects.get(pk=t.pk).current_balance for t in (self.a, self.b, self.hc))

    def test_same_currency_destination_amount_must_equal_source_amount(self):
        before = self.balances()
        resp = self.transfer(self.a, self.b, 10, 1000)
        self.assertEqual(resp.status_code, 400, resp.content.decode()[:200])
        self.assertIn('يساوي', resp.json()['message'])
        self.assertEqual(before, self.balances(), 'لا يجوز أن يتغير أي رصيد')

    def test_same_currency_equal_amounts_work(self):
        resp = self.transfer(self.a, self.b, 100, 100)
        self.assertEqual(resp.status_code, 200, resp.content.decode()[:200])
        self.assertEqual(self.balances()[:2], (Decimal('900.00'), Decimal('100.00')))

    def test_negative_zero_and_same_treasury_refused(self):
        before = self.balances()
        for src, dst, a, b in ((self.a, self.b, -100, -100), (self.a, self.b, 0, 0), (self.a, self.a, 10, 10)):
            resp = self.transfer(src, dst, a, b)
            self.assertEqual(resp.status_code, 400)
        self.assertEqual(before, self.balances())

    def test_cross_currency_local_to_hard_uses_rate(self):
        # 1000 محلي ÷ 500 = 2 دولار
        ok = self.transfer(self.a, self.hc, 1000, '2.00', rate=500)
        self.assertEqual(ok.status_code, 200, ok.content.decode()[:200])
        self.assertEqual(self.balances()[2], Decimal('2.00'))

    def test_cross_currency_mismatch_refused(self):
        before = self.balances()
        resp = self.transfer(self.a, self.hc, 1000, '20.00', rate=500)
        self.assertEqual(resp.status_code, 400)
        self.assertIn('سعر الصرف', resp.json()['message'])
        self.assertEqual(before, self.balances())

    def test_service_level_guard_independent_of_the_view(self):
        from apps.treasury.services import post_treasury_transfer
        with self.assertRaises(ValueError):
            post_treasury_transfer(self.tenant, self.a, self.b, 10, 1000, 1, '2026-12-05', user=self.user)
        self.assertEqual(self.balances()[:2], (Decimal('1000.00'), Decimal('0.00')))


class BankTransferGuardTests(TenantTestCase):
    subscription_plan = 'pro'

    def setUp(self):
        super().setUp()
        self.x = make_bank_account(self.tenant, name='بنك س', current_balance='1000')
        self.y = make_bank_account(self.tenant, name='بنك ص', current_balance='0')

    def test_same_currency_bank_transfer_cannot_create_money(self):
        resp = self.client.post(reverse('bank_accounts:transfer_api'), json.dumps({
            'from_bank_account': self.x.pk, 'to_bank_account': self.y.pk, 'from_amount': '10', 'to_amount': '1000',
            'exchange_rate': '1', 'transfer_date': '2026-12-05'}), content_type='application/json')
        # الشاشة تفرض المبلغ الواصل = المحوَّل عند اتحاد العملة؛ المهم ألا يُخلق مال.
        self.assertIn(resp.status_code, (200, 400), resp.content.decode()[:200])
        self.x.refresh_from_db()
        self.y.refresh_from_db()
        moved = Decimal('1000.00') - self.x.current_balance
        self.assertEqual(self.y.current_balance, moved)
        self.assertLessEqual(self.y.current_balance, Decimal('10.00'))

    def test_service_rejects_to_itself_and_equal_amounts_work(self):
        from apps.bank_accounts.services import post_bank_account_transfer
        with self.assertRaises(ValueError):
            post_bank_account_transfer(self.tenant, self.x, self.x, 10, 10, 1, '2026-12-05', user=self.user)
        post_bank_account_transfer(self.tenant, self.x, self.y, 100, 100, 1, '2026-12-05', user=self.user)
        self.x.refresh_from_db()
        self.y.refresh_from_db()
        self.assertEqual((self.x.current_balance, self.y.current_balance), (Decimal('900.00'), Decimal('100.00')))


class TwoHardCurrenciesTests(TenantTestCase):
    """المراجع الثاني (B9): خزينتا عملة صعبة بعملتين (دولار ويورو) كانتا تُعاملان كعملة واحدة فيُفرض تساوي المبلغين."""

    def test_different_hard_currencies_use_the_rate(self):
        from apps.treasury.services import post_treasury_transfer
        usd = make_treasury(self.tenant, name='دولار', current_balance='100', is_hard_currency=True, currency='USD')
        eur = make_treasury(self.tenant, name='يورو', current_balance='0', is_hard_currency=True, currency='EUR')
        post_treasury_transfer(self.tenant, usd, eur, 100, 92, Decimal('0.92'), '2026-12-05', user=self.user)
        eur.refresh_from_db()
        self.assertEqual(eur.current_balance, Decimal('92.00'))
