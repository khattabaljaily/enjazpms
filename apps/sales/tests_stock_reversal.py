"""
مخزون فاتورة البيع عند تكرار التعديل والإلغاء.

الخطأ الذي يحرسه (عميل 2027-01-02): التعديل الثاني لفاتورة مؤكدة كان يعكس كل حركات البيع السابقة، حتى ما عُكس
في التعديل الأول، فتزيد الكمية كل مرة. فاتورة بعشر حبات عُدّلت مرتين أعادت عشر حبات لم تدخل المخزن.
"""
import json
import tempfile
from datetime import date
from decimal import Decimal
from io import StringIO
from pathlib import Path

from django.core.management import call_command

from apps.core.test_utils import TenantTestCase, make_customer, make_item
from apps.sales.models import SaleInvoice, SaleInvoiceLine, StockMovement
from apps.sales.services import cancel_sale_invoice, confirm_sale_invoice, edit_confirmed_invoice
from apps.stocks.models import StockQuantity


class SaleStockReversalTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.customer = make_customer(self.tenant)
        self.item, self.other = self.stocked('صنف أول'), self.stocked('صنف ثانٍ')

    def stocked(self, name):
        item = make_item(self.tenant, name=name, cost_price='10', selling_price='20')
        StockQuantity.objects.update_or_create(tenant=self.tenant, item=item, stock=self.default_stock, defaults={'quantity': Decimal('100')})
        StockMovement.objects.create(tenant=self.tenant, item=item, stock=self.default_stock, movement_type='opening_in', direction='in',
                                     quantity=Decimal('100'), movement_date=date(2026, 12, 1), balance_after=Decimal('100'),
                                     reference_type='opening_balance', reference_id=item.pk)
        return item

    def qty(self, item=None):
        return StockQuantity.objects.get(tenant=self.tenant, item=item or self.item, stock=self.default_stock).quantity

    def assert_ledger_agrees(self):
        """الكمية = مجموع الحركات، و«الرصيد بعد» صحيح في كل سطر."""
        for item in (self.item, self.other):
            running = Decimal('0')
            for mv in StockMovement.objects.filter(tenant=self.tenant, item=item, stock=self.default_stock).order_by('pk'):
                running += mv.quantity if mv.direction == 'in' else -mv.quantity
                self.assertEqual(mv.balance_after, running, mv.notes)
            self.assertEqual(running, self.qty(item))

    def sell(self, *lines):
        invoice = SaleInvoice.objects.create(tenant=self.tenant, stock=self.default_stock, customer=self.customer, status='draft',
                                             invoice_date=date(2026, 12, 2), payment_method='credit', delivery_type='immediate')
        for item, quantity in lines or ((self.item, '10'),):
            line = SaleInvoiceLine(tenant=self.tenant, invoice=invoice, item=item, quantity=Decimal(quantity),
                                   unit_price=Decimal('20'), cost_price_snapshot=Decimal('10'), tax_rate=Decimal('0'))
            line.calculate()
            line.save()
        invoice.recalculate_totals()
        invoice.save()
        confirm_sale_invoice(invoice, self.user)
        invoice.refresh_from_db()
        return invoice

    def edit(self, invoice, *lines):
        edit_confirmed_invoice(invoice, {}, [{'item_id': item.pk, 'quantity': Decimal(q), 'unit_price': Decimal('20'), 'tax_rate': Decimal('0')}
                                             for item, q in lines], self.user)
        invoice.refresh_from_db()

    def test_every_edit_leaves_only_the_sold_quantity_out(self):
        invoice = self.sell()
        for quantity in ('10', '4', '12', '3'):
            self.edit(invoice, (self.item, quantity))
            self.assertEqual(self.qty(), 100 - Decimal(quantity))
        cancel_sale_invoice(invoice, self.user)
        self.assertEqual(self.qty(), 100)
        self.assert_ledger_agrees()

    def test_same_item_on_two_lines_and_items_swapped_between_edits(self):
        invoice = self.sell((self.item, '5'), (self.item, '2'))
        self.edit(invoice, (self.other, '6'))
        self.edit(invoice, (self.item, '1'), (self.item, '3'), (self.other, '2'))
        self.assertEqual((self.qty(), self.qty(self.other)), (96, 98))
        self.edit(invoice, (self.other, '1'))
        self.assertEqual((self.qty(), self.qty(self.other)), (100, 99))
        cancel_sale_invoice(invoice, self.user)
        self.assertEqual((self.qty(), self.qty(self.other)), (100, 100))
        self.assert_ledger_agrees()

    def test_second_cancel_from_a_stale_page_changes_nothing(self):
        invoice = self.sell()
        stale = SaleInvoice.objects.get(pk=invoice.pk)
        cancel_sale_invoice(invoice, self.user)
        with self.assertRaises(ValueError):
            cancel_sale_invoice(stale, self.user)
        with self.assertRaises(ValueError):
            edit_confirmed_invoice(stale, {}, [{'item_id': self.item.pk, 'quantity': Decimal('1'), 'unit_price': Decimal('20')}], self.user)
        self.assertEqual(self.qty(), 100)

    # ── تصحيح ما أفسده الخطأ قبل إصلاحه ──

    def old_edit(self, invoice, *lines):
        """التعديل كما كان قبل الإصلاح: يعكس كل حركات البيع، ما عُكس منها وما لم يُعكس."""
        for mv in list(StockMovement.objects.filter(reference_type='sale_invoice', reference_id=invoice.pk, movement_type='sale_out', is_reversal=False).order_by('-pk')):
            self.move(invoice, mv.item, 'in', mv.quantity, 'adjustment_in', True)
        invoice.lines.all().delete()
        for item, quantity in lines:
            self.move(invoice, item, 'out', Decimal(quantity), 'sale_out', False)
            SaleInvoiceLine.objects.create(tenant=self.tenant, invoice=invoice, item=item, quantity=Decimal(quantity), unit_price=Decimal('20'))

    def move(self, invoice, item, direction, quantity, kind, reversal):
        sq = StockQuantity.objects.get(tenant=self.tenant, item=item, stock=self.default_stock)
        sq.quantity += quantity if direction == 'in' else -quantity
        sq.save()
        StockMovement.objects.create(tenant=self.tenant, item=item, stock=self.default_stock, movement_type=kind, direction=direction, quantity=quantity,
                                     balance_after=sq.quantity, reference_type='sale_invoice', reference_id=invoice.pk, movement_date=date(2026, 12, 3),
                                     is_reversal=reversal, notes=f'بيع — فاتورة {invoice.invoice_number}')

    def repair(self, *args):
        out = StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            call_command('repair_sale_stock_reversals', *args, '--backup-dir', tmp, stdout=out)
            files = [json.loads(p.read_text(encoding='utf-8')) for p in Path(tmp).glob('*.json')]
        return out.getvalue(), files

    def test_repair_removes_the_phantom_returns_and_fixes_every_balance(self):
        invoice = self.sell((self.item, '10'), (self.other, '5'))
        self.old_edit(invoice, (self.item, '4'), (self.other, '5'))
        self.old_edit(invoice, (self.item, '7'), (self.other, '5'))         # +10 و+5 وهمية
        later = self.sell((self.item, '20'))
        self.old_edit(invoice, (self.item, '7'), (self.other, '5'))         # +14 و+10 وهمية
        self.assertEqual((self.qty(), self.qty(self.other)), (97, 110))
        healthy = StockMovement.objects.filter(reference_id=later.pk, reference_type='sale_invoice').count()

        preview, files = self.repair()
        self.assertEqual((self.qty(), files), (97, []), 'المعاينة لا تغيّر شيئاً')
        self.assertIn(invoice.invoice_number, preview)

        _, files = self.repair('--apply')
        self.assertEqual((self.qty(), self.qty(self.other)), (73, 95))
        self.assert_ledger_agrees()
        self.assertEqual(len(files[0]['deleted']), 6)
        self.assertEqual(StockMovement.objects.filter(reference_id=later.pk, reference_type='sale_invoice').count(), healthy)

        count = StockMovement.objects.count()
        self.repair('--apply')
        self.assertEqual((self.qty(), StockMovement.objects.count()), (73, count), 'التشغيل الثاني لا يغيّر شيئاً')
        cancel_sale_invoice(invoice, self.user)
        self.assertEqual(self.qty(), 80)

    def test_repair_handles_cancelled_invoices(self):
        invoice = self.sell()
        self.old_edit(invoice, (self.item, '10'))
        self.old_edit(invoice)
        SaleInvoice.objects.filter(pk=invoice.pk).update(status='cancelled')
        self.assertEqual(self.qty(), 110)
        self.repair('--apply')
        self.assertEqual(self.qty(), 100)
        self.assert_ledger_agrees()

    def test_repair_when_the_quantity_was_raised_then_edited_again(self):
        """من فاتورة حقيقية: 1 ثم 100 ثم 100. والتعديل يُسمى تعديلاً بعد التصحيح."""
        invoice = self.sell((self.item, '1'))
        self.old_edit(invoice, (self.item, '60'))
        self.old_edit(invoice, (self.item, '60'))
        StockMovement.objects.filter(is_reversal=True).update(notes='إلغاء فاتورة بيع: بيع')
        self.assertEqual(self.qty(), 41)
        self.repair('--apply')
        self.assertEqual(self.qty(), 40)
        self.assert_ledger_agrees()
        self.assertEqual([m.notes for m in StockMovement.objects.filter(is_reversal=True)], ['تعديل فاتورة بيع: بيع'] * 2)
