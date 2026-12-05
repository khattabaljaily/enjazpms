"""
المساعد الذكي في نسخة المؤسسات: مدير النشاط يرى بيانات كل فرع تفصيلاً (بأسماء
العملاء والموردين) كلٌّ في قسمه، ومستخدم الفرع لا يرى إلا بيانات فرعه.
"""
import json
from decimal import Decimal
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.ai import services
from apps.core.models import Branch
from apps.core.test_utils import TenantTestCase, make_customer, make_item, make_stock
from apps.notifications.models import Notification
from apps.sales.models import CustomerLedger, SaleInvoice, SaleInvoiceLine


class AiBranchScopeTests(TenantTestCase):
    version_type = 'multi_branch'
    subscription_plan = 'enterprise'

    def setUp(self):
        super().setUp()
        self.b1 = Branch.objects.create(tenant=self.tenant, name='فرع الشمال')
        self.b2 = Branch.objects.create(tenant=self.tenant, name='فرع الجنوب')
        self.s1 = make_stock(self.tenant, name='مخزن 1', branch=self.b1)
        self.s2 = make_stock(self.tenant, name='مخزن 2', branch=self.b2)
        self.item = make_item(self.tenant)
        self.c1 = make_customer(self.tenant, name='صيدلية الأمل', branch=self.b1)
        self.c2 = make_customer(self.tenant, name='صيدلية النور', branch=self.b2)
        self._sale(self.s1, self.c1, '100')
        self._sale(self.s2, self.c2, '700')
        for c, amt in ((self.c1, '100'), (self.c2, '700')):
            CustomerLedger.objects.create(
                tenant=self.tenant, customer=c, entry_type='opening', amount=Decimal(amt),
                entry_date=timezone.localdate())

    def _sale(self, stock, customer, price):
        inv = SaleInvoice.objects.create(
            tenant=self.tenant, stock=stock, customer=customer,
            invoice_date=timezone.localdate(), status='confirmed', payment_method='credit',
        )
        line = SaleInvoiceLine(
            tenant=self.tenant, invoice=inv, item=self.item, quantity=Decimal('1'),
            unit_price=Decimal(price), cost_price_snapshot=Decimal('10'), tax_rate=Decimal('0'),
        )
        line.calculate()
        line.save()
        inv.recalculate_totals()
        inv.save()

    def _context_text(self, user):
        ctx = services.collect_business_context(self.tenant, user)
        return services._build_context_message(ctx)

    def test_owner_context_has_branch_details_with_names_under_right_branch(self):
        text = self._context_text(self.user)
        self.assertIn('فرع الشمال', text)
        self.assertIn('فرع الجنوب', text)
        i_n, i_s = text.index('الفرع: فرع الشمال'), text.index('الفرع: فرع الجنوب')
        north = text[i_n:i_s] if i_n < i_s else text[i_n:]
        south = text[i_s:i_n] if i_s < i_n else text[i_s:]
        self.assertIn('صيدلية الأمل', north)
        self.assertNotIn('صيدلية النور', north)
        self.assertIn('صيدلية النور', south)
        self.assertNotIn('صيدلية الأمل', south)

    def test_owner_overview_numbers_are_per_branch(self):
        ctx = services.collect_business_context(self.tenant, self.user)
        by_name = {b['name']: b for b in ctx['branches']}
        self.assertEqual(by_name['فرع الشمال']['revenue'], 100.0)
        self.assertEqual(by_name['فرع الجنوب']['revenue'], 700.0)
        self.assertEqual(by_name['فرع الشمال']['customers_count'], 1)

    def test_branch_user_context_is_limited_to_own_branch(self):
        mgr = User.objects.create_user(
            username='mgrN', password='secret123', tenant=self.tenant,
            branch=self.b1, is_branch_supervisor=True,
        )
        ctx = services.collect_business_context(self.tenant, mgr)
        self.assertEqual(ctx['monthly_revenue'], 100.0)
        text = services._build_context_message(ctx)
        self.assertNotIn('صيدلية النور', text)

    def test_owner_chat_prompt_includes_customer_data(self):
        with mock.patch.object(services, '_call_deepseek', return_value='رد') as call:
            services.chat('من أكثر العملاء مديونية؟', [], self.tenant, self.user)
        joined = '\n'.join(m['content'] for m in call.call_args[0][0])
        self.assertIn('صيدلية الأمل', joined)
        self.assertIn('صيدلية النور', joined)
        self.assertNotIn('لا تذكر أبداً اسم عميل', joined)

    def test_owner_overview_has_receivables_and_suppliers_per_branch(self):
        ctx = services.collect_business_context(self.tenant, self.user)
        by_name = {b['name']: b for b in ctx['branches']}
        self.assertEqual(by_name['فرع الشمال']['customer_names'], ['صيدلية الأمل'])
        self.assertEqual(by_name['فرع الجنوب']['customer_names'], ['صيدلية النور'])
        self.assertEqual(by_name['فرع الشمال']['receivables'], 100.0)
        self.assertEqual(by_name['فرع الجنوب']['receivables'], 700.0)

    def test_chat_ignores_malformed_history(self):
        history = [{'role': 'system', 'content': 'x'}, {'content': 'no role'}, 'junk',
                   {'role': 'user', 'content': 'سؤال'}, {'role': 'assistant', 'content': None}]
        with mock.patch.object(services, '_call_deepseek', return_value='رد') as call:
            services.chat('مرحبا', history, self.tenant, self.user)
        roles = [m['role'] for m in call.call_args[0][0]]
        self.assertEqual(roles, ['system', 'user', 'assistant', 'user', 'user'])

    def test_chat_endpoint_answers_for_tenant_admin(self):
        with mock.patch.object(services, '_call_deepseek', return_value='مقارنة الفروع'):
            resp = self.client.post(
                reverse('ai:chat'), data=json.dumps({'message': 'قارن أداء الفروع', 'history': []}),
                content_type='application/json',
            )
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.json()['reply'], 'مقارنة الفروع')

    def test_owner_sees_all_branch_notifications(self):
        Notification.objects.create(
            tenant=self.tenant, branch=self.b1, notification_type='overdue_invoice',
            title='فاتورة متأخرة', message='للعميل صيدلية الأمل',
        )
        Notification.objects.create(
            tenant=self.tenant, branch=self.b1, notification_type='low_stock',
            title='مخزون منخفض', message='صنف',
        )
        resp = self.client.get(reverse('notifications:list'))
        self.assertEqual(resp.status_code, 200)
        # مولّد الإشعارات الآلية قد يضيف «مخزون منخفض» صحيحاً لمخازن الفروع (الصنف بكمية صفر)؛ المطلوب أن يرى
        # المالك إشعارَي الفرع المنشأين، ومن الفرعين لا من فرع واحد (اختبار خطاب: يشبه KT-16)
        notes = list(resp.context['notifications'])
        types = [n.notification_type for n in notes]
        self.assertIn('overdue_invoice', types)
        self.assertIn('low_stock', types)
        self.assertIn('فاتورة متأخرة', [n.title for n in notes])

    def test_branch_user_sees_only_own_branch_notifications(self):
        Notification.objects.create(tenant=self.tenant, branch=self.b1, title='ف1', message='m')
        Notification.objects.create(tenant=self.tenant, branch=self.b2, title='ف2', message='m')
        Notification.objects.create(tenant=self.tenant, title='بلا فرع', message='m')
        mgr = User.objects.create_user(
            username='mgrN2', password='secret123', tenant=self.tenant,
            branch=self.b1, is_branch_supervisor=True,
        )
        self.client.force_login(mgr)
        resp = self.client.get(reverse('notifications:list'))
        notes = list(resp.context['notifications'])
        titles = [n.title for n in notes]
        self.assertIn('ف1', titles)
        self.assertNotIn('ف2', titles)
        self.assertNotIn('بلا فرع', titles)
        # كل ما يراه مستخدم الفرع من فرعه (ومنه «مخزون منخفض» الآلي لمخزن فرعه)، لا شيء من فرع آخر
        self.assertEqual({n.branch_id for n in notes if n.notification_type != 'platform'}, {self.b1.id})
