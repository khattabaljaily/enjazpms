"""الدين القديم (الرصيد الافتتاحي) في مديونيات العملاء وكشف حساب المورد."""
from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from apps.agents.models import AgentLedger
from apps.core.models import TenantCapabilities
from apps.core.test_utils import TenantTestCase, make_agent, make_customer, make_supplier
from apps.purchases.models import SupplierLedger
from apps.purchases.reports import PurchasesReportGenerator
from apps.sales.models import CustomerLedger
from apps.sales.reports import SalesReportGenerator


class OpeningBalanceReportTests(TenantTestCase):
    subscription_plan = 'enterprise'

    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.start = self.today - timedelta(days=10)

    def entries(self, model, party, rows):
        running = Decimal('0')
        for days, amount in rows:
            running += Decimal(amount)
            model.objects.create(tenant=self.tenant, entry_date=self.today - timedelta(days=days), amount=amount,
                                 entry_type='invoice' if Decimal(amount) > 0 else 'payment', running_balance=running, **party)

    def test_customer_balances_equal_the_customer_page(self):
        moving = make_customer(self.tenant, name='أحمد', opening_balance='100000')
        make_customer(self.tenant, name='سعيد', opening_balance='700')
        self.entries(CustomerLedger, {'customer': moving}, [(3, '50000'), (1, '-20000')])
        report = SalesReportGenerator(self.tenant, self.start, self.today).get_customer_balances()
        shown = {row['name']: row['balance_raw'] for row in report['data']}
        self.assertEqual((shown['أحمد'], shown['سعيد']), (130000, 700))
        self.assertEqual(report['summary']['total_balance'], '130,700.00')
        self.assertEqual(report['summary']['total_debtors'], '2')

    def test_supplier_statement_adds_up(self):
        supplier = make_supplier(self.tenant, name='مورد', opening_balance='1000')
        self.entries(SupplierLedger, {'supplier': supplier}, [(20, '500'), (5, '300'), (2, '-200')])
        for start, opening in ((self.start, '1,500.00'), (self.today - timedelta(days=40), '1,000.00')):
            with self.subTest(start=start):
                total = PurchasesReportGenerator(self.tenant, start, self.today).get_supplier_statement(supplier.pk)['summary']
                value = {k: Decimal(v.replace(',', '')) for k, v in total.items()}
                self.assertEqual(total['opening_balance'], opening)
                self.assertEqual(total['closing_balance'], '1,600.00')
                self.assertEqual(value['opening_balance'] + value['total_debit'] - value['total_credit'], value['closing_balance'])

    def supplier_row(self, supplier, days, amount, ref, reversal=False, hc=None):
        SupplierLedger.objects.create(
            tenant=self.tenant, supplier=supplier, entry_date=self.today - timedelta(days=days), amount=amount,
            entry_type='invoice', running_balance=0, reference_type='purchase_invoice', reference_id=ref,
            is_reversal=reversal, hc_amount=hc)

    def statement(self, supplier, days=10):
        report = PurchasesReportGenerator(self.tenant, self.today - timedelta(days=days), self.today).get_supplier_statement(supplier.pk)
        value = {k: Decimal(v.replace(',', '')) for k, v in report['summary'].items()}
        self.assertEqual(value['opening_balance'] + value['total_debit'] - value['total_credit'], value['closing_balance'])
        self.assertEqual(Decimal(report['data'][-1]['running_balance'].replace(',', '')), value['closing_balance'])
        return value, report['data']

    def test_cancelled_purchase_leaves_no_trace_in_the_supplier_balance(self):
        supplier = make_supplier(self.tenant, name='مورد')
        self.supplier_row(supplier, 2, '500', 1)
        self.supplier_row(supplier, 2, '500', 2)
        self.supplier_row(supplier, 1, '-500', 1, reversal=True)
        value, data = self.statement(supplier)
        self.assertEqual((value['closing_balance'], len(data)), (500, 2))

    def test_edited_and_older_cancelled_purchases_still_add_up(self):
        supplier = make_supplier(self.tenant, name='مورد', opening_balance='100')
        self.supplier_row(supplier, 20, '300', 1)
        self.supplier_row(supplier, 5, '-300', 1, reversal=True)
        self.supplier_row(supplier, 4, '200', 2)
        self.supplier_row(supplier, 3, '-200', 2, reversal=True)
        self.supplier_row(supplier, 3, '250', 2)
        value, _ = self.statement(supplier)
        self.assertEqual((value['opening_balance'], value['closing_balance']), (400, 350))
        self.assertEqual(self.statement(supplier, days=40)[0]['closing_balance'], 350)

    def test_hard_currency_supplier_statement_adds_up_in_its_currency(self):
        self.tenant.hard_currency_mode = True
        self.tenant.save()
        supplier = make_supplier(self.tenant, name='مورد', opening_balance='10', currency='USD')
        self.supplier_row(supplier, 20, '5000', 1, hc='5')
        self.supplier_row(supplier, 5, '7000', 2, hc='7')
        self.supplier_row(supplier, 4, '7000', 3, hc='7')
        self.supplier_row(supplier, 2, '-7000', 2, reversal=True, hc='-7')
        value, _ = self.statement(supplier)
        self.assertEqual((value['opening_balance'], value['closing_balance']), (15, 22))

    def test_supplier_page_movements_ignore_a_cancelled_purchase(self):
        supplier = make_supplier(self.tenant, name='مورد', opening_balance='100')
        self.supplier_row(supplier, 2, '500', 1)
        self.supplier_row(supplier, 2, '500', 2)
        self.supplier_row(supplier, 1, '-500', 1, reversal=True)
        rows = self.client.get(reverse('suppliers:transactions_api', args=[supplier.pk])).json()['data']
        self.assertEqual({Decimal(r['running_balance']) for r in rows}, {Decimal('100'), Decimal('600')})

    def test_agent_statement_includes_the_opening_balance(self):
        TenantCapabilities.objects.update_or_create(tenant=self.tenant, defaults={'has_agents_module': True})
        agent = make_agent(self.tenant, opening_balance='1000')
        self.entries(AgentLedger, {'agent': agent}, [(20, '500'), (5, '300'), (2, '-200')])
        report = self.client.get(reverse('agents:statement'), {
            'agent_id': agent.pk, 'start_date': self.start.isoformat(), 'end_date': self.today.isoformat()}).context['report']
        self.assertEqual((report['summary']['opening_balance'], report['summary']['closing_balance']), (1500, 1600))
        self.assertEqual([e.running_balance for e in report['entries']], [1800, 1600])
