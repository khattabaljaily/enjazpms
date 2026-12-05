"""
اختبار خطاب 2026-12-05 — تقرير «المبيعات حسب المستخدم»: عمود «متوسط الفاتورة» (الملخص) و«الكمية الإجمالية»
(تفاصيل المستخدم) كانا فارغين دائماً في الصفحة، وتصديره يعطي خطأ 500 (KeyError). وتصدير «مدفوعات المبيعات»
يعطي 500 كلما وُجدت دفعة (KT-18). فشل قبل الإصلاح.
"""
import csv
import io
import json

from django.urls import reverse
from django.utils import timezone

from apps.core.test_utils import TenantTestCase, make_customer, make_item


class SalesByUserReportTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.item = make_item(self.tenant, name='صنف التقرير', cost_price='10', selling_price='30')
        self.set_quantity(self.item, self.default_stock, 100)
        self.customer = make_customer(self.tenant, name='عميل التقرير', credit_limit='100000')
        today = timezone.localdate().isoformat()
        for qty in (2, 4):   # فاتورتان: 60 و120 ⇒ المتوسط 90، والكميات 2 و4
            resp = self.client.post(reverse('sales:invoice_create'), json.dumps({'action': 'confirm', 'header': {
                'customer_id': self.customer.pk, 'stock_id': self.default_stock.pk, 'payment_method': 'cash',
                'invoice_date': today}, 'lines': [{'item_id': self.item.pk, 'quantity': qty, 'unit_price': '30'}]}),
                content_type='application/json')
            self.assertEqual(resp.status_code, 200, resp.content[:200])
        self.period = {'start_date': today, 'end_date': today}

    def csv_rows(self, resp):
        self.assertEqual(resp.status_code, 200)
        return list(csv.reader(io.StringIO(resp.content.decode('utf-8-sig'))))

    def test_summary_shows_average_on_page_and_in_export(self):
        page = self.client.get(reverse('reports:by_user_report'), self.period)
        self.assertEqual(page.context['report']['data'][0]['avg_invoice_amount'], '90.00')
        rows = self.csv_rows(self.client.get(reverse('reports:by_user_report_export'), self.period))
        self.assertIn('90.00', [c for r in rows for c in r])

    def test_user_detail_shows_quantity_on_page_and_in_export(self):
        params = dict(self.period, user_id=self.user.pk)
        page = self.client.get(reverse('reports:by_user_report'), params)
        self.assertEqual(sorted(r['total_quantity'] for r in page.context['report']['data']), ['2.00', '4.00'])
        rows = self.csv_rows(self.client.get(reverse('reports:by_user_report_export'), params))
        self.assertIn('4.00', [c for r in rows for c in r])

    def test_payments_export_works_with_payments(self):
        rows = self.csv_rows(self.client.get(reverse('reports:payments_report_export'), self.period))
        self.assertEqual(rows[0], ['تاريخ الدفع', 'العميل', 'طريقة الدفع', 'المبلغ', 'ملاحظات'])
        self.assertGreaterEqual(len(rows), 2)
