"""
اختبارات عكس قيود حساب العميل عند تعديل وإلغاء فاتورة البيع.

الخطأ الذي تحرسه: تعديل فاتورة مؤكدة (أو مجرد حفظها من شاشة التعديل) يعكس
قيودها ثم يعيد ترحيلها. كان الإلغاء بعدها يعكس القيد الأصلي مرة ثانية لأن
_reverse_customer_ledger كان يعكس كل قيد غير عكسي للمرجع، حتى ما سبق عكسه —
فيظهر رصيد العميل سالباً بقيمة الفاتورة بعد إلغائها.
"""
from datetime import date
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.db.models import Sum

from apps.core.test_utils import TenantTestCase, make_customer, make_item
from apps.sales.models import CustomerLedger, SaleInvoice, SaleInvoiceLine
from apps.sales.services import (
    cancel_sale_invoice,
    confirm_sale_invoice,
    edit_confirmed_invoice,
    record_customer_payment,
)
from apps.stocks.models import StockQuantity


class CustomerLedgerReversalTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.item = make_item(self.tenant, name='صنف القيود', cost_price='10', selling_price='20')
        StockQuantity.objects.update_or_create(
            tenant=self.tenant, item=self.item, stock=self.default_stock,
            defaults={'quantity': Decimal('100')},
        )
        self.customer = make_customer(self.tenant, name='شركة اختبار القيود')

    def balance(self):
        return (CustomerLedger.objects.filter(tenant=self.tenant, customer=self.customer)
                .aggregate(s=Sum('amount'))['s'] or Decimal('0'))

    def make_invoice(self, payment_method='credit', quantity='5', **extra):
        invoice = SaleInvoice.objects.create(
            tenant=self.tenant, stock=self.default_stock, customer=self.customer,
            invoice_date=date(2026, 12, 1), status='draft',
            payment_method=payment_method, delivery_type='immediate', **extra,
        )
        line = SaleInvoiceLine(
            tenant=self.tenant, invoice=invoice, item=self.item, quantity=Decimal(quantity),
            unit_price=Decimal('20'), cost_price_snapshot=Decimal('10'), tax_rate=Decimal('0'),
        )
        line.calculate()
        line.save()
        invoice.recalculate_totals()
        invoice.save(update_fields=['subtotal', 'tax_amount', 'grand_total', 'updated_at'])
        confirm_sale_invoice(invoice, self.user)
        invoice.refresh_from_db()
        return invoice

    def edit(self, invoice, quantity='5', header=None):
        edit_confirmed_invoice(invoice, header or {}, [{
            'item_id': self.item.id, 'unit_id': None, 'quantity': Decimal(quantity),
            'unit_price': Decimal('20'), 'discount_percent': Decimal('0'), 'tax_rate': Decimal('0'),
            'cost_price_snapshot': Decimal('10'), 'batch_number': '', 'serial_number': '',
            'expiry_date': None,
        }], self.user)
        invoice.refresh_from_db()

    def test_credit_invoice_edited_then_cancelled_leaves_zero_balance(self):
        invoice = self.make_invoice('credit')
        self.assertEqual(self.balance(), Decimal('100'))
        self.edit(invoice)
        self.assertEqual(self.balance(), Decimal('100'))
        cancel_sale_invoice(invoice, self.user)
        self.assertEqual(self.balance(), Decimal('0'))

    def test_credit_invoice_edited_twice_keeps_correct_balance(self):
        invoice = self.make_invoice('credit')
        self.edit(invoice, quantity='6')
        self.assertEqual(self.balance(), Decimal('120'))
        self.edit(invoice, quantity='4')
        self.assertEqual(self.balance(), Decimal('80'))
        cancel_sale_invoice(invoice, self.user)
        self.assertEqual(self.balance(), Decimal('0'))

    def test_cash_invoice_edited_then_cancelled_leaves_zero_balance(self):
        invoice = self.make_invoice('cash')
        self.edit(invoice)
        self.edit(invoice)
        self.assertEqual(self.balance(), Decimal('0'))
        cancel_sale_invoice(invoice, self.user)
        self.assertEqual(self.balance(), Decimal('0'))

    def test_mixed_invoice_edited_then_cancelled_leaves_zero_balance(self):
        invoice = self.make_invoice('mixed', cash_amount=Decimal('30'))
        self.assertEqual(self.balance(), Decimal('70'))
        self.edit(invoice, header={'cash_amount': Decimal('30')})
        self.assertEqual(self.balance(), Decimal('70'))
        cancel_sale_invoice(invoice, self.user)
        self.assertEqual(self.balance(), Decimal('0'))

    def test_credit_invoice_with_payment_cancelled_leaves_zero_balance(self):
        invoice = self.make_invoice('credit')
        record_customer_payment(invoice, Decimal('40'), 'cash', date(2026, 12, 2), user=self.user)
        self.assertEqual(self.balance(), Decimal('60'))
        invoice.refresh_from_db()
        cancel_sale_invoice(invoice, self.user)
        self.assertEqual(self.balance(), Decimal('0'))

    def test_insurance_payment_is_reversed_on_cancel(self):
        invoice = self.make_invoice('credit')
        record_customer_payment(invoice, Decimal('40'), 'insurance', date(2026, 12, 2), user=self.user)
        self.assertEqual(self.balance(), Decimal('60'))
        invoice.refresh_from_db()
        cancel_sale_invoice(invoice, self.user)
        self.assertEqual(self.balance(), Decimal('0'))

    def test_repair_command_fixes_balance_left_by_old_double_reversal(self):
        invoice = self.make_invoice('credit')
        self.edit(invoice)
        cancel_sale_invoice(invoice, self.user)
        # محاكاة السلوك القديم: قيد عكسي مكرر لقيد الفاتورة الأصلي
        CustomerLedger.objects.create(
            tenant=self.tenant, customer=self.customer, entry_type='invoice',
            amount=Decimal('-100'), entry_date=date(2026, 12, 3),
            reference_type='sale_invoice', reference_id=invoice.id, is_reversal=True,
        )
        self.assertEqual(self.balance(), Decimal('-100'))

        out = StringIO()
        call_command('repair_ledger_reversals', '--tenant', str(self.tenant.pk), stdout=out)
        self.assertIn(invoice.invoice_number, out.getvalue())
        self.assertEqual(self.balance(), Decimal('-100'))  # المعاينة لا تكتب

        call_command('repair_ledger_reversals', '--tenant', str(self.tenant.pk), '--apply', stdout=StringIO())
        self.assertEqual(self.balance(), Decimal('0'))

        out = StringIO()
        call_command('repair_ledger_reversals', '--tenant', str(self.tenant.pk), stdout=out)
        self.assertIn('0 قيد تصحيح', out.getvalue())

    def test_repair_command_restores_confirmed_invoice_edited_twice_by_old_code(self):
        invoice = self.make_invoice('credit')
        # محاكاة السلوك القديم بعد تعديلين: صافي قيود الفاتورة المؤكدة صار صفراً
        CustomerLedger.objects.create(
            tenant=self.tenant, customer=self.customer, entry_type='invoice',
            amount=Decimal('-100'), entry_date=date(2026, 12, 3),
            reference_type='sale_invoice', reference_id=invoice.id, is_reversal=True,
        )
        call_command('repair_ledger_reversals', '--tenant', str(self.tenant.pk), '--apply', stdout=StringIO())
        self.assertEqual(self.balance(), Decimal('100'))

    def test_repair_command_ignores_healthy_invoices(self):
        self.make_invoice('credit')
        cancelled = self.make_invoice('cash')
        cancel_sale_invoice(cancelled, self.user)
        out = StringIO()
        call_command('repair_ledger_reversals', '--tenant', str(self.tenant.pk), stdout=out)
        self.assertIn('0 قيد تصحيح', out.getvalue())
