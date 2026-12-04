"""
اختبارات مخزون أمر الشراء عند تعديله بعد التأكيد ثم إلغائه.

الأخطاء التي تحرسها:
  - الإلغاء كان يعكس حركة الإدخال الأصلية فقط ويتجاهل فروق التعديل: أمر زِيدت
    كميته يترك الزيادة في المخزن، وأمر قُلّلت كميته يُرفض إلغاؤه أو يخصم أكثر
    مما بقي منه.
  - تغيير مخزن الأمر عند التعديل كان يترك الكمية في المخزن القديم.
  - التقليل الذي لا يغطيه رصيد المخزن كان يخصم جزءاً منه بصمت.
"""
from datetime import date
from decimal import Decimal

from apps.core.test_utils import TenantTestCase, make_item, make_stock, make_supplier
from apps.purchases.models import PurchaseInvoice, PurchaseInvoiceLine
from apps.purchases.services import (
    cancel_purchase_invoice,
    confirm_purchase_invoice,
    edit_confirmed_purchase_invoice,
)
from apps.stocks.models import StockQuantity


class PurchaseStockReversalTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.stock = self.default_stock
        self.item = make_item(self.tenant, name='صنف مخزون الشراء', cost_price='10', selling_price='20')
        self.supplier = make_supplier(self.tenant, name='مورد مخزون الشراء')

    def qty(self, stock=None):
        sq = StockQuantity.objects.filter(tenant=self.tenant, stock=stock or self.stock, item=self.item).first()
        return sq.quantity if sq else Decimal('0')

    def make_invoice(self, quantity='5'):
        invoice = PurchaseInvoice.objects.create(
            tenant=self.tenant, supplier=self.supplier, stock=self.stock,
            invoice_date=date(2026, 12, 1), status='draft', payment_method='credit',
        )
        line = PurchaseInvoiceLine(
            tenant=self.tenant, invoice=invoice, item=self.item,
            quantity=Decimal(quantity), unit_cost=Decimal('10'), tax_rate=Decimal('0'),
        )
        line.calculate()
        line.save()
        invoice.recalculate_totals()
        invoice.save(update_fields=['subtotal', 'tax_amount', 'grand_total', 'updated_at'])
        confirm_purchase_invoice(invoice, self.user)
        invoice.refresh_from_db()
        return invoice

    def edit(self, invoice, quantity, header=None):
        edit_confirmed_purchase_invoice(invoice, header or {}, [{
            'item_id': self.item.id, 'quantity': quantity, 'unit_cost': '10',
            'tax_rate': '0', 'unit_id': None, 'unit_factor': '1',
        }], self.user)
        invoice.refresh_from_db()

    def test_cancel_after_increase_removes_the_increase_too(self):
        invoice = self.make_invoice('5')
        self.edit(invoice, '6')
        self.assertEqual(self.qty(), Decimal('6'))
        cancel_purchase_invoice(invoice, self.user)
        self.assertEqual(self.qty(), Decimal('0'))

    def test_cancel_after_decrease_removes_only_what_remains(self):
        invoice = self.make_invoice('5')
        self.edit(invoice, '4')
        self.assertEqual(self.qty(), Decimal('4'))
        cancel_purchase_invoice(invoice, self.user)
        self.assertEqual(self.qty(), Decimal('0'))

    def test_cancel_after_decrease_keeps_stock_from_other_sources(self):
        self.set_quantity(self.item, self.stock, '10')
        invoice = self.make_invoice('5')
        self.assertEqual(self.qty(), Decimal('15'))
        self.edit(invoice, '3')
        self.assertEqual(self.qty(), Decimal('13'))
        cancel_purchase_invoice(invoice, self.user)
        self.assertEqual(self.qty(), Decimal('10'))

    def test_repeated_edits_then_cancel(self):
        invoice = self.make_invoice('5')
        self.edit(invoice, '6')
        self.edit(invoice, '4')
        self.edit(invoice, '9')
        self.assertEqual(self.qty(), Decimal('9'))
        cancel_purchase_invoice(invoice, self.user)
        self.assertEqual(self.qty(), Decimal('0'))

    def test_changing_stock_on_edit_moves_the_quantity(self):
        other = make_stock(self.tenant, name='مخزن فرعي للشراء')
        invoice = self.make_invoice('5')
        self.edit(invoice, '5', header={'stock': other})
        self.assertEqual(self.qty(self.stock), Decimal('0'))
        self.assertEqual(self.qty(other), Decimal('5'))
        cancel_purchase_invoice(invoice, self.user)
        self.assertEqual(self.qty(self.stock), Decimal('0'))
        self.assertEqual(self.qty(other), Decimal('0'))

    def test_decrease_not_covered_by_stock_is_rejected_without_changes(self):
        invoice = self.make_invoice('5')
        # بيع/صرف 4 من الكمية خارج أمر الشراء
        self.set_quantity(self.item, self.stock, '1')
        with self.assertRaises(ValueError):
            self.edit(invoice, '2')
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'confirmed')
        self.assertEqual(self.qty(), Decimal('1'))
        self.assertEqual(invoice.lines.get().quantity, Decimal('5'))
