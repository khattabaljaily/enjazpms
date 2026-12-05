"""
اختبار خطاب 2026-12-05 — KT-36: «سرعة النظام 98%» رقم ثابت مكتوب في قالب اللوحة لا يقيس شيئاً؛
وKT-37: «نسبة تحصيل الفواتير» كانت عدد الفواتير المسددة كلياً ÷ عدد الفواتير، والعنوان يوحي بالقيمة.
فشل قبل الإصلاح.
"""
import json
from django.urls import reverse
from django.utils import timezone

from apps.core.test_utils import TenantTestCase, make_customer, make_item


class DashboardIndicatorTests(TenantTestCase):
    def test_no_fixed_speed_indicator_for_the_owner(self):
        # اللوحة كما يراها المالك (اللوحة المموّهة لمن لا صلاحية له بيانات توضيحية مقصودة)
        page = self.client.get(reverse('core:dashboard')).content.decode()
        self.assertNotIn('سرعة النظام', page)
        self.assertNotIn('98%', page)

    def test_collection_rate_is_by_value(self):
        item = make_item(self.tenant, name='صنف اللوحة', cost_price='1', selling_price='10')
        self.set_quantity(item, self.default_stock, 1000)
        customer = make_customer(self.tenant, name='عميل اللوحة', credit_limit='100000')
        today = timezone.localdate().isoformat()
        for qty, method in ((100, 'cash'), (10, 'credit')):   # 1000 مدفوعة كاملة، و100 آجلة غير مدفوعة
            resp = self.client.post(reverse('sales:invoice_create'), json.dumps({'action': 'confirm', 'header': {
                'customer_id': customer.pk, 'stock_id': self.default_stock.pk, 'payment_method': method,
                'invoice_date': today, 'due_date': today},
                'lines': [{'item_id': item.pk, 'quantity': qty, 'unit_price': '10'}]}), content_type='application/json')
            self.assertEqual(resp.status_code, 200, resp.content[:200])
        page = self.client.get(reverse('core:dashboard'))
        # بالقيمة: 1000 من 1100 = 90% (بالعدد كانت 50%)
        self.assertEqual(page.context['stats']['payment_percentage'], 90)
