"""تقرير حركة الأصناف: لا يرسل آلاف الأسطر دفعة واحدة، وأرصدة أول المدة وآخرها صحيحة، والتعديل لا يُسمى إلغاءً."""
import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from apps.core import pdf
from apps.core.models import Settings
from apps.core.test_utils import TenantTestCase, make_customer, make_item
from apps.sales.models import SaleInvoice, SaleInvoiceLine, StockMovement
from apps.sales.services import cancel_sale_invoice, confirm_sale_invoice, edit_confirmed_invoice
from apps.stocks.models import Stock, StockQuantity
from apps.stocks.reports import StocksReportGenerator


class ItemMovementReportTests(TenantTestCase):
    subscription_plan = 'enterprise'

    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.item = make_item(self.tenant, name='شبك', cost_price='10', selling_price='20')

    def move(self, direction, quantity, day, stock=None):
        sq, _ = StockQuantity.objects.get_or_create(tenant=self.tenant, item=self.item, stock=stock or self.default_stock)
        sq.quantity += Decimal(quantity) if direction == 'in' else -Decimal(quantity)
        sq.save()
        StockMovement.objects.create(tenant=self.tenant, item=self.item, stock=sq.stock, movement_type=f'adjustment_{direction}', direction=direction,
                                     quantity=Decimal(quantity), balance_after=sq.quantity, movement_date=day)

    def summary(self, start, end=None, **extra):
        return StocksReportGenerator(self.tenant, start, end or self.today).get_item_movement_report(item_id=self.item.pk, **extra)['summary']

    def test_opening_inside_the_period_is_not_counted_twice(self):
        self.move('in', 18, self.today - timedelta(days=3))
        StockQuantity.objects.update(opening_quantity=18)
        self.move('out', 5, self.today)
        got = self.summary(self.today - timedelta(days=30))
        self.assertEqual((got['opening_qty'], got['total_in'], got['total_out'], got['closing_qty']), ('0.00', '18.00', '5.00', '13.00'))
        got = self.summary(self.today)
        self.assertEqual((got['opening_qty'], got['closing_qty']), ('18.00', '13.00'))
        got = self.summary(self.today - timedelta(days=30), self.today - timedelta(days=1))
        self.assertEqual((got['opening_qty'], got['closing_qty']), ('0.00', '18.00'))

    def test_opening_covers_every_stock(self):
        other = Stock.objects.create(tenant=self.tenant, name='مخزن ثانٍ', code='S2')
        self.move('in', 7, self.today - timedelta(days=9))
        self.move('in', 4, self.today - timedelta(days=8), other)
        self.assertEqual(self.summary(self.today)['opening_qty'], '11.00')
        self.assertEqual(self.summary(self.today, stock_id=other.pk)['opening_qty'], '4.00')

    def test_page_is_short_but_totals_pdf_and_export_are_complete(self):
        for _ in range(250):
            self.move('in', 1, self.today)
        url = reverse('stocks:reports:item_movement_report')
        for page, rows in ((None, 100), (2, 100), (3, 50)):
            r = self.client.get(url, {'page': page} if page else {})
            self.assertEqual(r.content.decode().count('<td class="text-muted" style="font-size:.8rem;">'), rows)
            self.assertContains(r, f'صفحة {page or 1} من 3')
            self.assertEqual(r.context['report']['summary']['total_in'], '250.00')
        self.assertContains(self.client.get(url, {'item_id': self.item.pk}), f'?item_id={self.item.pk}&amp;page=2')
        taken = []
        with mock.patch.object(pdf, 'html_to_pdf', lambda html: taken.append(html) or b'%PDF'):
            self.client.get(url, {'_pdf': '1'})
        self.assertEqual(taken[0].count('<td class="text-muted" style="font-size:.8rem;">'), 250)
        self.assertEqual(len(self.client.get(reverse('stocks:reports:item_movement_report_export')).content.decode().splitlines()), 251)

    def test_edit_is_called_edit_in_the_report_and_on_the_product_screen(self):
        self.move('in', 50, self.today)
        invoice = SaleInvoice.objects.create(tenant=self.tenant, stock=self.default_stock, customer=make_customer(self.tenant), status='draft',
                                             invoice_date=self.today, payment_method='credit', delivery_type='immediate')
        SaleInvoiceLine.objects.create(tenant=self.tenant, invoice=invoice, item=self.item, quantity=10, unit_price=20)
        confirm_sale_invoice(invoice, self.user)
        edit_confirmed_invoice(invoice, {}, [{'item_id': self.item.pk, 'quantity': Decimal('3'), 'unit_price': Decimal('20')}], self.user)
        cancel_sale_invoice(invoice, self.user)
        labels = ['إلغاء', 'تعديل']        # الأحدث أولاً
        report = StocksReportGenerator(self.tenant, self.today, self.today).get_item_movement_report()
        self.assertEqual([r['reversal_label'] for r in report['data'] if r['is_reversal']], labels)
        shown = self.client.get(reverse('items:transactions_api', args=[self.item.pk])).json()['data']
        self.assertEqual([m['reversal_label'] for m in shown['movements'] if m['is_reversal']], labels)
        self.assertEqual(Decimal(shown['movements'][0]['balance_after']), Decimal(shown['current_qty']))


class DocumentsAreLockedTests(SimpleTestCase):
    """كل تأكيد أو إلغاء يقرأ الحالة من قاعدة البيانات بقفل، وداخل transaction: ضغطتان لا تطبقان الأثر مرتين."""

    def test_status_is_locked_before_it_is_checked(self):
        found = 0
        for path in Path(settings.BASE_DIR, 'apps').glob('*/*services.py'):
            text = path.read_text(encoding='utf-8')
            for m in re.finditer(r'((?:^@[^\n]*\n)*)^def ((?:cancel|confirm|deliver|edit)_\w+)\(.*?(?=^def |^@|\Z)', text, re.S | re.M):
                check = re.search(r'^    if \w+\.status', m.group(0), re.M)
                if not check:
                    continue
                found += 1
                with self.subTest(service=f'{path.parent.name}.{m.group(2)}'):
                    before = m.group(0)[:check.start()]
                    self.assertTrue('lock_status(' in before or 'select_for_update' in before)
                    self.assertIn('atomic', m.group(1))
        self.assertGreater(found, 15)


class PopupTablesShownOnPhonesTests(SimpleTestCase):
    """ملفات الصفحات تخفي .cx-table-wrap على الجوال، فكانت نافذة «سجل حركة المنتج» تُفتح فارغة."""

    def test_table_inside_a_popup_is_never_hidden(self):
        css = Path(settings.BASE_DIR, 'static/css/components.css').read_text(encoding='utf-8')
        self.assertRegex(css, r'(?m)^\.modal \.cx-table-wrap:not\(\.cx-table-wrap--stack\) \{ display: block !important; \}')
