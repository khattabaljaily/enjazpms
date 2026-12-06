"""
KT-47 (مسح الواجهات، الجولة الثالثة): مرتجع بيع بطريقة استرداد غير معروفة (مثل «credit») كان يُؤكَّد، فتعود
البضاعة إلى المخزن ولا يُسجَّل أي استرداد للعميل، ويظهر في تقرير المرتجعات بالكلمة الإنجليزية. ومثله مرتجع
الشراء. وكان «رصيد دائن» على فاتورة بلا عميل يُؤكَّد بلا أي أثر مالي. فشلت هذه الاختبارات قبل الإصلاح.
"""
from datetime import date
from decimal import Decimal

from apps.core.test_utils import TenantTestCase, make_item, make_supplier
from apps.purchases.models import PurchaseInvoice, PurchaseInvoiceLine, PurchaseReturn, PurchaseReturnLine
from apps.purchases.services import confirm_purchase_invoice, confirm_purchase_return
from apps.sales.models import SaleInvoice, SaleInvoiceLine, SaleReturn, SaleReturnLine
from apps.sales.services import confirm_sale_invoice, confirm_sale_return
from apps.stocks.models import StockQuantity

DAY = date(2026, 9, 15)


class RefundMethodGuardTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.item = make_item(self.tenant, name='شاحن', cost_price='40', selling_price='100')
        self.set_quantity(self.item, self.default_stock, '50')

    def qty(self):
        return StockQuantity.objects.get(stock=self.default_stock, item=self.item).quantity

    def _sale(self):
        inv = SaleInvoice.objects.create(tenant=self.tenant, stock=self.default_stock, invoice_date=DAY,
                                         status='draft', payment_method='cash')
        line = SaleInvoiceLine(tenant=self.tenant, invoice=inv, item=self.item, quantity=Decimal('3'),
                               unit_price=Decimal('100'), cost_price_snapshot=Decimal('40'), tax_rate=Decimal('0'))
        line.calculate()
        line.save()
        inv.recalculate_totals()
        inv.save()
        confirm_sale_invoice(inv, self.user)
        return inv

    def _sale_return(self, inv, method):
        ret = SaleReturn.objects.create(tenant=self.tenant, original_invoice=inv, return_date=DAY, refund_method=method)
        SaleReturnLine.objects.create(tenant=self.tenant, sale_return=ret, invoice_line=inv.lines.get(), item=self.item,
                                      returned_quantity=Decimal('1'), unit_price=Decimal('100'))
        return ret

    def test_sale_return_with_unknown_refund_method_is_refused_and_stock_unchanged(self):
        inv = self._sale()
        before = self.qty()
        ret = self._sale_return(inv, 'credit')
        with self.assertRaisesMessage(ValueError, 'طريقة الاسترداد غير صحيحة'):
            confirm_sale_return(ret, self.user)
        ret.refresh_from_db()
        self.assertEqual(ret.status, 'draft')
        self.assertEqual(self.qty(), before)

    def test_sale_return_to_balance_needs_a_customer(self):
        inv = self._sale()  # بلا عميل
        ret = self._sale_return(inv, 'balance')
        with self.assertRaisesMessage(ValueError, 'الرصيد الدائن يتطلب'):
            confirm_sale_return(ret, self.user)

    def test_sale_return_cash_still_confirms(self):
        inv = self._sale()
        before = self.qty()
        ret = self._sale_return(inv, 'cash')
        confirm_sale_return(ret, self.user)
        self.assertEqual(self.qty(), before + 1)

    def test_purchase_return_with_unknown_refund_method_is_refused(self):
        supplier = make_supplier(self.tenant)
        pi = PurchaseInvoice.objects.create(tenant=self.tenant, supplier=supplier, stock=self.default_stock,
                                            invoice_date=DAY, status='draft', payment_method='credit')
        line = PurchaseInvoiceLine(tenant=self.tenant, invoice=pi, item=self.item, quantity=Decimal('2'),
                                   unit_cost=Decimal('40'), tax_rate=Decimal('0'))
        line.calculate()
        line.save()
        pi.recalculate_totals()
        pi.save(update_fields=['subtotal', 'tax_amount', 'grand_total', 'updated_at'])
        confirm_purchase_invoice(pi, self.user)
        before = self.qty()
        pr = PurchaseReturn.objects.create(tenant=self.tenant, original_invoice=pi, return_date=DAY, refund_method='credit')
        PurchaseReturnLine.objects.create(tenant=self.tenant, purchase_return=pr, invoice_line=line, item=self.item,
                                          returned_quantity=Decimal('1'), unit_cost=Decimal('40'))
        with self.assertRaisesMessage(ValueError, 'طريقة التسوية غير صحيحة'):
            confirm_purchase_return(pr, self.user)
        self.assertEqual(self.qty(), before)
