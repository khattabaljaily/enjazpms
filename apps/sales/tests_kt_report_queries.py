"""
اختبار خطاب 2026-12-05 — KT-32: أربعة تقارير تنفّذ استعلاماً لكل عميل أو صنف (N+1): «المبيعات حسب العميل»
458 استعلاماً لسنة بيانات، و«أرصدة العملاء» 319، و«المبيعات حسب الصنف» 209، و«هامش الربح» 657.
الشرط: عدد الاستعلامات ثابت لا يزيد بزيادة العملاء والأصناف، والأرقام صحيحة، والترتيب رقمي
(كان نصياً على المبلغ المنسّق فيأتي 9,000 قبل 10,000). فشل قبل الإصلاح.
"""
import json
from decimal import Decimal

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.core.test_utils import TenantTestCase, make_customer, make_item
from apps.sales.reports import SalesReportGenerator


class ReportQueryCountTests(TenantTestCase):
    subscription_plan = 'pro'

    def add_sales(self, n, start=0):
        today = timezone.localdate().isoformat()
        for i in range(start, start + n):
            item = make_item(self.tenant, name=f'صنف {i}', cost_price='5', selling_price='10')
            self.set_quantity(item, self.default_stock, 100000)
            customer = make_customer(self.tenant, name=f'عميل {i}', credit_limit='100000000')
            qty = 1 if i == 0 else 1000 * i   # العميل 0 أصغر مبلغ: يجب أن يأتي آخراً
            resp = self.client.post(reverse('sales:invoice_create'), json.dumps({'action': 'confirm', 'header': {
                'customer_id': customer.pk, 'stock_id': self.default_stock.pk, 'payment_method': 'credit',
                'invoice_date': today, 'due_date': today},
                'lines': [{'item_id': item.pk, 'quantity': qty, 'unit_price': '10'}]}), content_type='application/json')
            self.assertEqual(resp.status_code, 200, resp.content[:200])

    def count(self, method):
        today = timezone.localdate()
        gen = SalesReportGenerator(self.tenant, today, today)
        with CaptureQueriesContext(connection) as ctx:
            result = getattr(gen, method)()
        return len(ctx.captured_queries), result

    def test_query_count_does_not_grow_with_customers_and_items(self):
        methods = ('get_by_customer_report', 'get_by_item_report', 'get_customer_balances', 'get_profit_margin_report')
        self.add_sales(3)
        small = {m: self.count(m)[0] for m in methods}
        self.add_sales(9, start=3)
        large = {m: self.count(m)[0] for m in methods}
        self.assertEqual(small, large, 'عدد الاستعلامات يجب ألا يزيد بزيادة العملاء والأصناف')

    def test_values_and_numeric_order(self):
        self.add_sales(12)
        _, by_customer = self.count('get_by_customer_report')
        names = [r['customer_name'] for r in by_customer['data']]
        self.assertEqual(names[0], 'عميل 11')
        self.assertEqual(names[-1], 'عميل 0')
        top = by_customer['data'][0]
        self.assertEqual((top['invoice_count'], top['total_amount'], top['total_quantity']),
                         ('1', '110,000.00', '11,000.00'))
        _, by_item = self.count('get_by_item_report')
        self.assertEqual(by_item['data'][0]['item_name'], 'صنف 11')
        self.assertEqual(by_item['data'][-1]['item_name'], 'صنف 0')
        self.assertEqual(by_item['data'][0]['quantity_sold'], '11,000.00')
        _, balances = self.count('get_customer_balances')
        by_name = {r['name']: r['balance_raw'] for r in balances['data']}
        self.assertEqual(by_name['عميل 11'], 110000.0)
        _, margin = self.count('get_profit_margin_report')
        self.assertEqual(margin['data'][0]['gross_profit'], '55,000.00')
