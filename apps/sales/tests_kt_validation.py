"""
اختبار خطاب 2026-12-05 — حرس المدخلات والخصم في المبيعات (KT-02، KT-03، KT-06، KT-07، KT-14).

كل اختبار هنا فشل قبل الإصلاح ونجح بعده. ما تحرسه:
  - فاتورة البيع ونقطة البيع ودفعة الفاتورة تقبل كمية/سعراً/خصماً/ضريبة/دفعة سالبة،
    فتزيد المخزون أو تنقص الخزينة أو ترفع إجمالي العميل.
  - «أدنى سعر بيع» في الصنف لا يُطبَّق في البيع؛ وصلاحية «الخصم الحر» الجديدة (قرار المالك).
  - تكلفة البند تُؤخذ من الخادم دائماً لا من الطلب.
"""
import json
from decimal import Decimal

from django.urls import reverse

from apps.accounts.models import PermissionGroup, User
from apps.core.test_utils import TenantTestCase, make_customer, make_item
from apps.sales.discount_policy import can_free_discount
from apps.sales.models import SaleInvoice, SaleInvoiceLine
from apps.sales.services import confirm_sale_invoice, record_customer_payment
from apps.stocks.models import StockQuantity
from apps.treasury.models import Treasury

CASHIER_KEYS = ['view_dashboard', 'add_sales', 'view_sales', 'change_sales', 'view_customers', 'view_items']


class SalesInputGuardBase(TenantTestCase):
    subscription_plan = 'pro'

    def setUp(self):
        super().setUp()
        self.item = make_item(self.tenant, name='دواء الحرس', cost_price='40', selling_price='100',
                              min_selling_price=Decimal('90'))
        StockQuantity.objects.update_or_create(
            tenant=self.tenant, item=self.item, stock=self.default_stock,
            defaults={'quantity': Decimal('50')})
        self.customer = make_customer(self.tenant, name='عميل الحرس', credit_limit='1000000')
        group = PermissionGroup.objects.create(
            tenant=self.tenant, name='كاشير الحرس', permissions={k: True for k in CASHIER_KEYS})
        self.cashier = User.objects.create_user(username='kt-cashier', password='x12345678', tenant=self.tenant)
        group.users.add(self.cashier)
        self.group = group

    # ---- مساعدات ----
    def qty(self):
        return StockQuantity.objects.get(tenant=self.tenant, item=self.item, stock=self.default_stock).quantity

    def treasury(self):
        return Treasury.objects.get(pk=self.default_treasury.pk).current_balance

    def invoices(self):
        return SaleInvoice.objects.filter(tenant=self.tenant).exclude(status='cancelled').count()

    def post_invoice(self, line=None, header=None, action='confirm'):
        body_line = {'item_id': self.item.pk, 'quantity': 1, 'unit_price': '100'}
        body_line.update(line or {})
        head = {'customer_id': self.customer.pk, 'stock_id': self.default_stock.pk, 'payment_method': 'cash',
                'invoice_date': '2026-12-05'}
        head.update(header or {})
        return self.client.post(reverse('sales:invoice_create'), json.dumps(
            {'action': action, 'header': head, 'lines': [body_line]}), content_type='application/json')

    def assertRefused(self, resp, before, msg_part=None):
        self.assertEqual(resp.status_code, 400, resp.content.decode()[:300])
        self.assertFalse(resp.json()['success'])
        if msg_part:
            self.assertIn(msg_part, resp.json()['message'])
        self.assertEqual(before, (self.qty(), self.treasury(), self.invoices()), 'الرفض يجب ألا يغيّر شيئاً')

    def state(self):
        return (self.qty(), self.treasury(), self.invoices())


class HardRulesTests(SalesInputGuardBase):
    """قواعد صلبة لكل مستخدم حتى مالك النشاط وصاحب الخصم الحر."""

    def test_negative_and_zero_quantity_refused(self):
        for q in ('-3', '0'):
            before = self.state()
            self.assertRefused(self.post_invoice({'quantity': q}), before, 'أكبر من الصفر')

    def test_negative_price_discount_tax_refused_even_for_owner(self):
        for line, part in (({'unit_price': '-100'}, 'سالباً'), ({'discount_percent': '-50'}, 'سالباً'),
                           ({'tax_rate': '-10'}, 'بين 0 و100'), ({'tax_rate': '1000'}, 'بين 0 و100')):
            before = self.state()
            self.assertRefused(self.post_invoice(line), before, part)

    def test_non_numeric_and_nan_refused_with_arabic_message(self):
        for bad in ('NaN', 'Infinity', 'abc'):
            before = self.state()
            resp = self.post_invoice({'quantity': bad})
            self.assertEqual(resp.status_code, 400)
            self.assertNotIn('decimal', resp.json()['message'].lower())
            self.assertEqual(before, self.state())

    def test_negative_invoice_discount_and_payment_amounts_refused(self):
        for head in ({'invoice_discount_type': 'fixed', 'invoice_discount_value': '-500'},
                     {'cash_amount': '-100'}, {'bank_amount': '-100'}):
            before = self.state()
            self.assertRefused(self.post_invoice(header=head), before)

    def test_pos_negative_quantity_and_cash_refused(self):
        before = self.state()
        for body in ({'lines': [{'item_id': self.item.pk, 'quantity': -2, 'unit_price': '100'}], 'payment_method': 'cash'},
                     {'lines': [{'item_id': self.item.pk, 'quantity': 1, 'unit_price': '100'}], 'payment_method': 'cash',
                      'cash_amount': '-100'}):
            body['stock_id'] = self.default_stock.pk
            resp = self.client.post(reverse('sales:pos_checkout_api'), json.dumps(body), content_type='application/json')
            self.assertEqual(resp.status_code, 400, resp.content.decode()[:200])
            self.assertEqual(before, self.state())

    def test_edit_confirmed_invoice_with_negative_quantity_changes_nothing(self):
        self.assertEqual(self.post_invoice().status_code, 200)
        inv = SaleInvoice.objects.filter(tenant=self.tenant).latest('pk')
        before = self.state()
        resp = self.client.post(reverse('sales:invoice_edit', args=[inv.pk]), json.dumps({
            'action': 'confirm', 'header': {'customer_id': self.customer.pk, 'stock_id': self.default_stock.pk,
                                           'payment_method': 'cash', 'invoice_date': '2026-12-05'},
            'lines': [{'item_id': self.item.pk, 'quantity': -3, 'unit_price': '100'}]}), content_type='application/json')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(before, self.state())
        inv.refresh_from_db()
        self.assertEqual(inv.status, 'confirmed')

    def test_line_model_safety_net(self):
        inv = SaleInvoice.objects.create(tenant=self.tenant, customer=self.customer, stock=self.default_stock,
                                         invoice_date='2026-12-05', payment_method='cash')
        for kw in ({'quantity': Decimal('-1')}, {'quantity': Decimal('0')}, {'unit_price': Decimal('-5')},
                   {'discount_percent': Decimal('-1')}, {'tax_rate': Decimal('101')}):
            args = dict(tenant=self.tenant, invoice=inv, item=self.item, quantity=Decimal('1'),
                        unit_price=Decimal('10'), discount_percent=Decimal('0'), tax_rate=Decimal('0'))
            args.update(kw)
            with self.assertRaises(ValueError):
                SaleInvoiceLine(**args).calculate()


class MinSellingPriceAndFreeDiscountTests(SalesInputGuardBase):
    """قرار المالك: بلا «الخصم الحر» يحكم «أدنى سعر بيع»؛ ومعها لا قيد."""

    def test_cashier_cannot_sell_below_min_price(self):
        self.client.force_login(self.cashier)
        self.assertFalse(can_free_discount(self.cashier))
        for line in ({'unit_price': '50'}, {'discount_percent': '50'}, {'discount_percent': '150'}):
            before = self.state()
            self.assertRefused(self.post_invoice(line), before, 'أدنى سعر بيع')

    def test_cashier_invoice_discount_cannot_go_below_floor(self):
        self.client.force_login(self.cashier)
        for head in ({'invoice_discount_type': 'percent', 'invoice_discount_value': '50'},
                     {'invoice_discount_type': 'fixed', 'invoice_discount_value': '500'}):
            before = self.state()
            self.assertRefused(self.post_invoice(header=head), before, 'أدنى أسعار البيع')

    def test_cashier_can_sell_at_or_above_min_price(self):
        self.client.force_login(self.cashier)
        resp = self.post_invoice({'discount_percent': '10'})  # 100 -> 90 = الحد بالضبط
        self.assertEqual(resp.status_code, 200, resp.content.decode()[:300])

    def test_item_without_min_price_only_blocks_negative_net(self):
        free_item = make_item(self.tenant, name='بلا حد', cost_price='5', selling_price='20')
        StockQuantity.objects.update_or_create(tenant=self.tenant, item=free_item, stock=self.default_stock,
                                               defaults={'quantity': Decimal('10')})
        self.client.force_login(self.cashier)
        ok = self.post_invoice({'item_id': free_item.pk, 'unit_price': '20', 'discount_percent': '50'})
        self.assertEqual(ok.status_code, 200, ok.content.decode()[:200])
        bad = self.post_invoice({'item_id': free_item.pk, 'unit_price': '20', 'discount_percent': '150'})
        self.assertEqual(bad.status_code, 400)

    def test_owner_has_free_discount_by_default_and_can_discount_beyond_100(self):
        self.assertTrue(can_free_discount(self.user))  # مدير النشاط
        resp = self.post_invoice({'discount_percent': '200'})
        self.assertEqual(resp.status_code, 200, resp.content.decode()[:300])
        inv = SaleInvoice.objects.filter(tenant=self.tenant).latest('pk')
        self.assertEqual(inv.grand_total, Decimal('0.00'))

    def test_group_grant_gives_cashier_free_discount(self):
        self.client.force_login(self.cashier)
        self.assertEqual(self.post_invoice({'unit_price': '50'}).status_code, 400)
        self.group.permissions['free_discount'] = True
        self.group.save()
        cashier = User.objects.get(pk=self.cashier.pk)
        self.assertTrue(can_free_discount(cashier))
        self.assertEqual(self.post_invoice({'unit_price': '50'}).status_code, 200)

    def test_branch_supervisor_does_not_get_it_automatically(self):
        from apps.accounts.permissions import SUPERVISOR_GRANT_ONLY_KEYS
        self.assertIn('free_discount', SUPERVISOR_GRANT_ONLY_KEYS)

    def test_client_cannot_set_cost_snapshot_for_anyone(self):
        resp = self.post_invoice({'cost_price_snapshot': '0.01'})
        self.assertEqual(resp.status_code, 200)
        line = SaleInvoiceLine.objects.filter(tenant=self.tenant).latest('pk')
        self.assertEqual(line.cost_price_snapshot, Decimal('40.00'))


class PaymentGuardTests(SalesInputGuardBase):
    def make_credit_invoice(self):
        self.assertEqual(self.post_invoice({'quantity': 4}, {'payment_method': 'credit'}).status_code, 200)
        return SaleInvoice.objects.filter(tenant=self.tenant).latest('pk')

    def test_negative_zero_and_nan_payments_refused_no_change(self):
        inv = self.make_credit_invoice()
        for amount in ('-50', '0', 'NaN', 'abc'):
            before = (self.treasury(), SaleInvoice.objects.get(pk=inv.pk).paid_amount)
            resp = self.client.post(reverse('sales:record_payment', args=[inv.pk]),
                                    json.dumps({'amount': amount, 'method': 'cash'}), content_type='application/json')
            self.assertEqual(resp.status_code, 400, f'{amount}: {resp.content.decode()[:200]}')
            self.assertEqual(before, (self.treasury(), SaleInvoice.objects.get(pk=inv.pk).paid_amount))

    def test_service_rejects_non_positive_amount(self):
        inv = self.make_credit_invoice()
        for amount in (Decimal('-1'), Decimal('0'), Decimal('NaN')):
            with self.assertRaises(ValueError):
                record_customer_payment(inv, amount, 'cash', '2026-12-05', user=self.user)

    def test_payment_reply_shows_values_after_the_payment(self):
        inv = self.make_credit_invoice()  # 4 x 100 = 400
        resp = self.client.post(reverse('sales:record_payment', args=[inv.pk]),
                                json.dumps({'amount': '150', 'method': 'cash'}), content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(Decimal(body['paid_amount']), Decimal('150'))
        self.assertEqual(Decimal(body['remaining']), Decimal('250'))


class FloorBypassThroughDraftTests(SalesInputGuardBase):
    """
    المراجع الثاني (B1): كاشير بلا «الخصم الحر» يحفظ مسودة بسعر 200 وخصم فاتورة 50% (الصافي 100 ≥ الحد 90)،
    ثم يعدّلها بسعر 100 دون إرسال الخصم (فيبقى 50% المحفوظ والتحقق يرى صفراً)، ثم يؤكدها: الصافي 50 تحت الحد.
    التأكيد يعيد التحقق من حال الفاتورة في القاعدة نفسها.
    """

    def test_edit_then_confirm_cannot_go_below_the_floor(self):
        self.client.force_login(self.cashier)
        resp = self.post_invoice({'unit_price': '200'}, header={'invoice_discount_type': 'percent',
                                                                 'invoice_discount_value': '50'}, action='draft')
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        inv = SaleInvoice.objects.filter(tenant=self.tenant, status='draft').latest('pk')
        resp = self.client.post(reverse('sales:invoice_edit', args=[inv.pk]), json.dumps({
            'action': 'draft', 'header': {'customer_id': self.customer.pk, 'stock_id': self.default_stock.pk,
                                          'payment_method': 'cash', 'invoice_date': '2026-12-05'},
            'lines': [{'item_id': self.item.pk, 'quantity': 1, 'unit_price': '100'}]}), content_type='application/json')
        inv.refresh_from_db()
        before = self.state()
        resp = self.client.post(reverse('sales:invoice_confirm', args=[inv.pk]))
        inv.refresh_from_db()
        self.assertEqual(inv.status, 'draft', f'تأكيد تحت الحد: {resp.content.decode()[:200]}')
        self.assertIn('أدنى', resp.json()['message'])
        self.assertEqual(before, self.state())

    def test_owner_with_free_discount_can_confirm_the_same_draft(self):
        self.client.force_login(self.user)
        resp = self.post_invoice({'unit_price': '100'}, header={'invoice_discount_type': 'percent',
                                                                 'invoice_discount_value': '50'}, action='draft')
        inv = SaleInvoice.objects.filter(tenant=self.tenant, status='draft').latest('pk')
        resp = self.client.post(reverse('sales:invoice_confirm', args=[inv.pk]))
        inv.refresh_from_db()
        self.assertEqual(inv.status, 'confirmed', resp.content[:200])


class DiscountBeyondHundredTests(SalesInputGuardBase):
    """المراجع الثاني (B3): المالك (الخصم الحر) يخصم 200% على صنف بضريبة 15% ⇒ كانت مبالغ البند والضريبة والإجمالي
    سالبة (-15). قرار المالك يسمح بالخصم فوق 100%، لكن صافي البند لا ينزل تحت الصفر ولا ضريبة على سالب."""

    def test_line_discount_over_100_clamps_at_zero(self):
        from apps.items.models import Item
        Item.objects.filter(pk=self.item.pk).update(tax_rate=Decimal('15'), min_selling_price=Decimal('0'))
        self.client.force_login(self.user)
        resp = self.post_invoice({'unit_price': '100', 'discount_percent': '200', 'tax_rate': '15'})
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        inv = SaleInvoice.objects.filter(tenant=self.tenant).latest('pk')
        line = inv.lines.get()
        self.assertEqual((line.line_subtotal, line.tax_amount, line.line_total),
                         (Decimal('0.00'), Decimal('0.00'), Decimal('0.00')))
        self.assertEqual(inv.grand_total, Decimal('0.00'))
        self.assertGreaterEqual(inv.invoice_discount_amount, Decimal('0'))
