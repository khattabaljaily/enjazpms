"""تقييم المخزون: القيمة بالتكلفة وبالبيع والربح المتوقع، والعملة الصعبة لمن يعمل بها فقط."""
from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from apps.core.test_utils import TenantTestCase, make_item


class ValuationReportTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.item = make_item(self.tenant, name='صنف مسعّر', cost_price='4000', selling_price='6000')
        self.set_quantity(self.item, self.default_stock, '10')
        self.url = reverse('stocks:reports:valuation_report')
        self.csv_url = reverse('stocks:reports:valuation_report_export')

    def _hard_currency(self, updated_at, rate='2000'):
        self.tenant.hard_currency_mode = True
        self.tenant.hard_currency = 'USD'
        self.tenant.exchange_rate = Decimal(rate)
        self.tenant.exchange_rate_updated_at = updated_at
        self.tenant.save()

    def test_cost_sale_and_profit(self):
        summary = self.client.get(self.url).context['report']['summary']
        self.assertEqual((summary['total_value'], summary['total_sale'], summary['total_profit']),
                         ('40,000.00', '60,000.00', '20,000.00'))

    def test_ordinary_tenant_sees_no_hard_currency(self):
        self.tenant.exchange_rate = Decimal('2000')   # سعر قديم باقٍ والوضع مغلق
        self.tenant.save()
        page = self.client.get(self.url)
        self.assertIsNone(page.context['report']['hc'])
        self.assertNotContains(page, 'rpt-rate-note')
        self.assertNotContains(page, 'class="rpt-hc"')
        csv = self.client.get(self.csv_url).content.decode()
        self.assertNotIn('USD', csv)
        self.assertNotIn('سعر الصرف', csv)

    def test_hard_currency_shows_dollars_and_todays_rate(self):
        self._hard_currency(timezone.now())
        page = self.client.get(self.url)
        summary = page.context['report']['summary']
        self.assertEqual((summary['total_value_hc'], summary['total_sale_hc'], summary['total_profit_hc']),
                         ('20.00', '30.00', '10.00'))
        self.assertContains(page, 'بسعر الصرف اليوم')
        self.assertContains(page, '2,000.00')
        csv = self.client.get(self.csv_url).content.decode()
        self.assertIn('القيمة بالبيع (USD)', csv)
        self.assertIn('سعر الصرف المستخدم', csv)

    def test_old_rate_is_not_called_todays_rate(self):
        self._hard_currency(timezone.now() - timedelta(days=5))
        page = self.client.get(self.url)
        self.assertNotContains(page, 'بسعر الصرف اليوم')
        self.assertContains(page, 'قبل 5 يوم')
        self.assertContains(page, reverse('core:exchange_rate_page'))

    def test_missing_rate_does_not_break(self):
        self._hard_currency(None, rate='0')
        page = self.client.get(self.url)
        self.assertContains(page, 'لم يُسجَّل سعر الصرف بعد')
        self.assertEqual(self.client.get(self.csv_url).status_code, 200)

    def test_unpriced_items_are_reported(self):
        free = make_item(self.tenant, name='بلا سعر', cost_price='10', selling_price='0')
        self.set_quantity(free, self.default_stock, '1')
        page = self.client.get(self.url)
        self.assertEqual(page.context['report']['summary']['no_sale_count'], 1)
        self.assertContains(page, 'أصناف بلا سعر بيع: 1')
