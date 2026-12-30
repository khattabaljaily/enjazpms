"""الدين القديم (الرصيد الافتتاحي) في مديونيات العملاء وكشف حساب المورد."""
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from apps.core.test_utils import TenantTestCase, make_customer, make_supplier
from apps.purchases.models import SupplierLedger
from apps.purchases.reports import PurchasesReportGenerator
from apps.sales.models import CustomerLedger
from apps.sales.reports import SalesReportGenerator


class OpeningBalanceReportTests(TenantTestCase):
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
