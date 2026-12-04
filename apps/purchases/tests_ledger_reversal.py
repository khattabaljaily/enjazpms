"""
اختبارات عكس قيود حساب المورد عند تعديل وإلغاء أمر الشراء.

الأخطاء التي تحرسها:
  - تعديل أمر شراء مؤكد ثم إلغاؤه كان يعكس قيد الأمر الأصلي مرتين.
  - إلغاء/تعديل أمر شراء نقدي/بنكي/مختلط لم يكن يعكس قيد السداد المرحَّل عند
    التأكيد (purchase_payment_cash/bank)، فيبقى رصيد المورد خاطئاً.
"""
from datetime import date
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.db.models import Sum

from apps.core.test_utils import TenantTestCase, make_item, make_supplier
from apps.purchases.models import PurchaseInvoice, PurchaseInvoiceLine, SupplierLedger
from apps.purchases.services import (
    cancel_purchase_invoice,
    confirm_purchase_invoice,
    edit_confirmed_purchase_invoice,
)
from apps.treasury.services import post_treasury_receipt


class SupplierLedgerReversalTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.item = make_item(self.tenant, name='صنف مشتريات القيود', cost_price='10', selling_price='20')
        self.supplier = make_supplier(self.tenant, name='مورد اختبار القيود')
        post_treasury_receipt(self.tenant, Decimal('10000'), date(2026, 12, 1))

    def balance(self):
        return (SupplierLedger.objects.filter(tenant=self.tenant, supplier=self.supplier)
                .aggregate(s=Sum('amount'))['s'] or Decimal('0'))

    def make_invoice(self, payment_method='credit', quantity='5', **extra):
        invoice = PurchaseInvoice.objects.create(
            tenant=self.tenant, supplier=self.supplier, stock=self.default_stock,
            invoice_date=date(2026, 12, 1), status='draft', payment_method=payment_method, **extra,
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

    def edit(self, invoice, quantity='5', header=None):
        edit_confirmed_purchase_invoice(invoice, header or {}, [{
            'item_id': self.item.id, 'quantity': quantity, 'unit_cost': '10',
            'tax_rate': '0', 'unit_id': None, 'unit_factor': '1',
        }], self.user)
        invoice.refresh_from_db()

    def test_cash_purchase_cancelled_leaves_zero_balance(self):
        invoice = self.make_invoice('cash')
        self.assertEqual(self.balance(), Decimal('0'))
        cancel_purchase_invoice(invoice, self.user)
        self.assertEqual(self.balance(), Decimal('0'))

    def test_cash_purchase_edited_keeps_zero_balance_then_cancel(self):
        invoice = self.make_invoice('cash')
        self.edit(invoice, quantity='6')
        self.assertEqual(self.balance(), Decimal('0'))
        cancel_purchase_invoice(invoice, self.user)
        self.assertEqual(self.balance(), Decimal('0'))

    def test_credit_purchase_edited_twice_then_cancelled(self):
        invoice = self.make_invoice('credit')
        self.assertEqual(self.balance(), Decimal('50'))
        self.edit(invoice, quantity='6')
        self.assertEqual(self.balance(), Decimal('60'))
        self.edit(invoice, quantity='5')
        self.assertEqual(self.balance(), Decimal('50'))
        cancel_purchase_invoice(invoice, self.user)
        self.assertEqual(self.balance(), Decimal('0'))

    def test_mixed_purchase_edited_then_cancelled(self):
        invoice = self.make_invoice('mixed', cash_amount=Decimal('20'))
        self.assertEqual(self.balance(), Decimal('30'))
        self.edit(invoice, header={'cash_amount': Decimal('20')})
        self.assertEqual(self.balance(), Decimal('30'))
        cancel_purchase_invoice(invoice, self.user)
        self.assertEqual(self.balance(), Decimal('0'))

    def test_repair_command_fixes_cancelled_cash_purchase_from_old_code(self):
        invoice = self.make_invoice('credit')
        cancel_purchase_invoice(invoice, self.user)
        # محاكاة السلوك القديم: قيد سداد نقدي عند التأكيد لم يُعكس عند الإلغاء
        SupplierLedger.objects.create(
            tenant=self.tenant, supplier=self.supplier, entry_type='payment',
            amount=Decimal('-50'), entry_date=date(2026, 12, 1),
            reference_type='purchase_payment_cash', reference_id=invoice.id,
        )
        self.assertEqual(self.balance(), Decimal('-50'))

        call_command('repair_ledger_reversals', '--tenant', str(self.tenant.pk), stdout=StringIO())
        self.assertEqual(self.balance(), Decimal('-50'))

        call_command('repair_ledger_reversals', '--tenant', str(self.tenant.pk), '--apply', stdout=StringIO())
        self.assertEqual(self.balance(), Decimal('0'))

    def test_repair_command_ignores_healthy_purchases(self):
        self.make_invoice('cash')
        cancelled = self.make_invoice('cash')
        cancel_purchase_invoice(cancelled, self.user)
        out = StringIO()
        call_command('repair_ledger_reversals', '--tenant', str(self.tenant.pk), stdout=out)
        self.assertIn('0 قيد تصحيح', out.getvalue())
