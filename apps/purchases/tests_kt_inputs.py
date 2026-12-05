"""
اختبار خطاب 2026-12-05 — حرس مدخلات أمر الشراء: كمية/تكلفة/ضريبة سالبة، وكمية صفر، والدفع المختلط الزائد،
ودفعة المورد بمبلغ غير رقمي (كانت تعطي خطأ 500).
"""
import json
from decimal import Decimal

from django.urls import reverse

from apps.core.test_utils import TenantTestCase, make_item, make_supplier
from apps.purchases.models import PurchaseInvoice
from apps.stocks.models import StockQuantity
from apps.treasury.models import Treasury


class PurchaseInputGuardTests(TenantTestCase):
    subscription_plan = 'pro'

    def setUp(self):
        super().setUp()
        self.item = make_item(self.tenant, name='صنف الشراء', cost_price='10', selling_price='20')
        self.supplier = make_supplier(self.tenant, name='مورد الحرس')
        Treasury.objects.filter(pk=self.default_treasury.pk).update(current_balance=Decimal('5000'))

    def state(self):
        return (StockQuantity.objects.filter(tenant=self.tenant, item=self.item).values_list('quantity', flat=True).first(),
                Treasury.objects.get(pk=self.default_treasury.pk).current_balance,
                PurchaseInvoice.objects.filter(tenant=self.tenant).exclude(status='cancelled').count())

    def post(self, line=None, header=None):
        ln = {'item_id': self.item.pk, 'quantity': 1, 'unit_cost': '10'}
        ln.update(line or {})
        hd = {'supplier_id': self.supplier.pk, 'stock_id': self.default_stock.pk, 'payment_method': 'cash',
              'invoice_date': '2026-12-05'}
        hd.update(header or {})
        return self.client.post(reverse('purchases:order_create'), json.dumps(
            {'action': 'confirm', 'header': hd, 'lines': [ln]}), content_type='application/json')

    def test_negative_zero_and_nan_values_refused_without_any_effect(self):
        for line in ({'quantity': -3}, {'quantity': 0}, {'unit_cost': '-10'}, {'tax_rate': '-10'}, {'tax_rate': '1000'},
                     {'quantity': 'NaN'}, {'unit_cost': 'Infinity'}):
            before = self.state()
            resp = self.post(line)
            self.assertEqual(resp.status_code, 400, f'{line}: {resp.content.decode()[:150]}')
            self.assertNotIn('class', resp.json()['message'])
            self.assertEqual(before, self.state(), f'{line}: لا أثر على المخزون ولا الخزينة ولا الأوامر')

    def test_mixed_payment_cannot_exceed_total_and_negative_cash_refused(self):
        before = self.state()
        self.assertEqual(self.post(header={'payment_method': 'mixed', 'cash_amount': '5000', 'bank_amount': '0'}).status_code, 400)
        self.assertEqual(self.post(header={'cash_amount': '-100'}).status_code, 400)
        self.assertEqual(before, self.state())

    def test_normal_purchase_still_works(self):
        resp = self.post({'quantity': 5, 'unit_cost': '12'})
        self.assertEqual(resp.status_code, 200, resp.content.decode()[:200])
        self.assertEqual(self.state()[0], Decimal('5.0000'))


class SupplierAndExpenseAmountTests(TenantTestCase):
    subscription_plan = 'pro'

    def test_supplier_payment_non_numeric_amount_is_a_clear_400_not_500(self):
        supplier = make_supplier(self.tenant, name='مورد الدفعات')
        for bad in ('NaN', 'abc', '-5', '0', '1e30'):
            resp = self.client.post(reverse('suppliers:payments_create'), json.dumps(
                {'supplier_id': supplier.pk, 'amount': bad, 'method': 'cash'}), content_type='application/json')
            self.assertEqual(resp.status_code, 400, f'{bad}: {resp.status_code}')
            self.assertNotIn('decimal', resp.json()['message'].lower())

    def test_customer_payment_non_numeric_amount_is_a_clear_400(self):
        from apps.core.test_utils import make_customer
        customer = make_customer(self.tenant, name='عميل الدفعات')
        for bad in ('NaN', 'abc', '-5', '0'):
            resp = self.client.post(reverse('customers:payments_create'), json.dumps(
                {'customer_id': customer.pk, 'amount': bad, 'method': 'cash'}), content_type='application/json')
            self.assertEqual(resp.status_code, 400, f'{bad}: {resp.status_code}')

    def test_expense_huge_amount_is_a_clear_400_not_500(self):
        from apps.expenses.models import ExpenseCategory
        cat = ExpenseCategory.objects.create(tenant=self.tenant, name='تصنيف', is_active=True)
        resp = self.client.post(reverse('expenses:create_api'), json.dumps({
            'category_id': cat.pk, 'amount': '1e20', 'payment_method': 'cash', 'description': 'x',
            'expense_date': '2026-12-05'}), content_type='application/json')
        self.assertEqual(resp.status_code, 400)


class PurchaseServiceGuardTests(PurchaseInputGuardTests):
    """المراجع الثاني: (B5) الحرس كان في شاشة أمر الشراء وحدها، فمسودة بتكلفة سالبة (من تحويل عرض سعر مورد)
    تُؤكَّد ويدخل الصنف بتكلفة سالبة؛ و(KT-22) «NaN» في مبلغ رأس الأمر يعطي 500."""

    def test_service_refuses_negative_cost_draft(self):
        from apps.purchases.models import PurchaseInvoiceLine
        from apps.purchases.services import confirm_purchase_invoice
        resp = self.post({'quantity': 2, 'unit_cost': '10'}, header={'payment_method': 'credit'})
        inv = PurchaseInvoice.objects.filter(tenant=self.tenant).latest('pk')
        inv.status = 'draft'
        inv.save(update_fields=['status'])
        PurchaseInvoiceLine.objects.filter(invoice=inv).update(unit_cost=Decimal('-10'))
        before = self.state()
        with self.assertRaises(ValueError):
            confirm_purchase_invoice(inv, self.user, reapply_stock=True)
        self.assertEqual(before, self.state())

    def test_nan_header_amount_is_400(self):
        self.client.raise_request_exception = False
        before = self.state()
        for bad in ('NaN', 'Infinity'):
            resp = self.post(header={'payment_method': 'mixed', 'cash_amount': bad, 'bank_amount': '0'})
            self.assertEqual(resp.status_code, 400, (bad, resp.content[:150]))
        self.assertEqual(before, self.state())
