"""المطبوع متعدد الصفحات: الجدول يبدأ في الصفحة الأولى ويكمل بعدها، فلا تخرج ورقة شبه فارغة.

كل مستند يُطبع فعلاً بالمتصفح بأعداد أصناف مختلفة وبحجمي خط، ثم يُقاس امتلاء كل ورقة (فاتورة عميل 2026-12-31: الأولى بلا أصناف).
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from apps.core import pdf
from apps.core.models import Settings
from apps.core.print_size import KEY
from apps.core.test_utils import TenantTestCase, make_customer, make_item, make_supplier
from apps.purchases.models import PurchaseInvoice, PurchaseInvoiceLine
from apps.sales import sharing
from apps.sales.models import SaleInvoice, SaleInvoiceLine, SaleQuote, SaleQuoteLine
from apps.stocks.models import StockDestruction, StockDestructionLine

ROWS = (1, 13, 20, 24, 45, 90)
# ما يجوز أن يبقى فارغاً أسفل ورقة ليست الأخيرة: كتلة الإجماليات والتذييل التي لا تُقسم
MIN_FILL = 60
CSS = Path(settings.BASE_DIR) / 'static' / 'css'
# ملفات static المصدر نفسها، لا نسخة staticfiles المجمّعة التي قد تكون أقدم من التعديل
SOURCE_STATIC = {**settings.STORAGES, 'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}}
can_print = bool(pdf.browser_path() and shutil.which('pdftotext'))


def sheets(data):
    """لكل ورقة: (نسبة الامتلاء، النص)."""
    with tempfile.NamedTemporaryFile(suffix='.pdf') as fh:
        fh.write(data)
        fh.flush()
        text = subprocess.run(['pdftotext', '-bbox', fh.name, '-'], capture_output=True, text=True, check=True).stdout
    out = []
    for height, body in re.findall(r'<page width="[\d.]+" height="([\d.]+)">(.*?)</page>', text, re.S):
        bottom = max((float(y) for y in re.findall(r'yMax="([\d.]+)"', body)), default=0)
        out.append((round(100 * bottom / float(height)), ' '.join(re.findall(r'>([^<>]+)</word>', body))))
    return out


@override_settings(STORAGES=SOURCE_STATIC)
@unittest.skipUnless(can_print, 'لا يوجد متصفح أو pdftotext على الجهاز')
class PrintedDocumentsTests(TenantTestCase):
    subscription_plan = 'enterprise'

    def lines(self, model, parent, count, **values):
        for _ in range(count):
            line = model(tenant=self.tenant, item=self.item, **parent, **values)
            if hasattr(line, 'calculate'):
                line.calculate()
            line.save()

    def pages(self, count):
        """{اسم المستند: صفحته كما تُرسل للمتصفح}."""
        today, stock, price = date(2026, 12, 31), self.default_stock, {'quantity': Decimal('2'), 'unit_price': Decimal('100')}
        invoice = SaleInvoice.objects.create(tenant=self.tenant, stock=stock, customer=self.customer, invoice_date=today,
                                             status='confirmed', payment_method='credit')
        self.lines(SaleInvoiceLine, {'invoice': invoice}, count, cost_price_snapshot=Decimal('40'), tax_rate=Decimal('0'), **price)
        quote = SaleQuote.objects.create(tenant=self.tenant, customer=self.customer, quote_date=today, **self.quote_extra(stock))
        self.lines(SaleQuoteLine, {'quote': quote}, count, **price)
        order = PurchaseInvoice.objects.create(tenant=self.tenant, stock=stock, supplier=self.supplier, invoice_date=today)
        self.lines(PurchaseInvoiceLine, {'invoice': order}, count, quantity=Decimal('2'), unit_cost=Decimal('40'))
        destruction = StockDestruction.objects.create(tenant=self.tenant, stock=stock, destruction_date=today, status='confirmed')
        self.lines(StockDestructionLine, {'destruction': destruction}, count, quantity=Decimal('1'))
        got = {}
        for name, make in (
            ('فاتورة', lambda: sharing.InvoiceDocument(invoice).pdf()),
            ('عرض سعر', lambda: sharing.QuoteDocument(quote).pdf()),
            ('شاشة عرض السعر', lambda: self.client.get(reverse('sales:quote_detail', args=[quote.pk]), {'_pdf': '1'})),
            ('أمر شراء', lambda: self.client.get(reverse('purchases:order_detail', args=[order.pk]), {'_pdf': '1'})),
            ('شهادة إتلاف', lambda: self.client.get(reverse('stocks:destruction_detail', args=[destruction.pk]), {'_pdf': '1'})),
        ):
            taken = []
            keep = lambda html: taken.append(html) or b'%PDF'   # noqa: E731
            with mock.patch.object(pdf, 'html_to_pdf', keep), mock.patch.object(sharing, 'html_to_pdf', keep):
                make()
            if taken:
                got[name] = taken[0]
        return got

    @staticmethod
    def quote_extra(stock):
        return {'stock': stock} if any(f.name == 'stock' for f in SaleQuote._meta.fields) else {}

    def test_no_sheet_is_left_almost_empty(self):
        self.item = make_item(self.tenant, name='COMPRESSOR')
        self.customer, self.supplier = make_customer(self.tenant), make_supplier(self.tenant)
        row = Settings.objects.get_or_create(tenant=self.tenant)[0]
        jobs = []
        for size in ('normal', 'xlarge'):
            row.custom_settings = {**(row.custom_settings or {}), KEY: size}
            row.save()
            for count in ROWS:
                pages = self.pages(count)
                self.assertGreaterEqual(set(pages), {'فاتورة', 'عرض سعر', 'أمر شراء', 'شهادة إتلاف'})
                jobs += [(name, size, count, html) for name, html in pages.items()]
        with mock.patch.object(pdf, 'SLOT_WAIT', 120), ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda job: sheets(pdf.html_to_pdf(job[3])), jobs))
        for (name, size, count, _), result in zip(jobs, results):
            with self.subTest(document=name, size=size, rows=count, fill=[fill for fill, _ in result]):
                self.assertIn('COMPRESSOR', result[0][1], 'الورقة الأولى بلا أصناف')
                self.assertEqual(sum(text.count('COMPRESSOR') for _, text in result), count)
                for fill, _ in result[:-1]:
                    self.assertGreaterEqual(fill, MIN_FILL, 'ورقة شبه فارغة')
                for _, text in result[1:]:
                    self.assertIn('COMPRESSOR', text, 'ورقة فيها الإجماليات أو التذييل وحدها')

    def test_long_reports_start_on_the_first_sheet(self):
        styles = ''.join(f'<style>{(CSS / name).read_text()}</style>' for name in ('main.css', 'components.css', 'reports_base.css'))
        for count in (20, 60):
            html = (f'<html dir="rtl"><head>{styles}</head><body><div class="printable-scene"><div class="rpt-hero">تقرير</div><div class="rpt-panel">'
                    '<div class="rpt-panel-header">جدول</div><div class="table-responsive"><table class="table"><thead><tr><th>الصنف</th>'
                    f'</tr></thead><tbody>{"<tr><td>COMPRESSOR</td></tr>" * count}</tbody></table></div></div></div></body></html>')
            result = sheets(pdf.html_to_pdf(html))
            with self.subTest(rows=count, fill=[fill for fill, _ in result]):
                self.assertIn('COMPRESSOR', result[0][1])
                self.assertTrue(all(fill >= MIN_FILL for fill, _ in result[:-1]))

    def test_long_price_list_starts_on_the_first_sheet(self):
        styles = ''.join(f'<style>{(CSS / name).read_text()}</style>' for name in ('main.css', 'store_price_list.css'))
        group = ('<section class="pl-agent"><h2 class="pl-agent__title">وكيل</h2><table class="pl-table"><thead><tr><th>الصنف</th><th>السعر</th></tr></thead>'
                 '<tbody>{}</tbody></table></section>')
        row = '<tr><td class="pl-col-name">COMPRESSOR</td><td class="pl-col-price">100</td></tr>'
        for count in (20, 60):
            html = (f'<html dir="rtl"><head>{styles}</head><body><main class="pl-main"><div class="pl-list">{group.format(row * 5)}{group.format(row * count)}'
                    '</div></main></body></html>')
            result = sheets(pdf.html_to_pdf(html))
            with self.subTest(rows=count, fill=[fill for fill, _ in result]):
                self.assertGreaterEqual(result[0][1].count('COMPRESSOR'), 20)
                self.assertTrue(all(fill >= MIN_FILL for fill, _ in result[:-1]))


class PrintRulesTests(SimpleTestCase):
    """لا يُمنع انقسام حاوية قد يكون فيها جدول طويل؛ المنع لكتل صغيرة معروفة فقط."""
    SMALL = re.compile(r'(\btr|print-end|customer-box|summary|footer|info-item|kpi-grid|kpi-card|rate-note|val-totals|agent__title|verify)$')

    def test_only_small_blocks_are_kept_whole(self):
        for path in sorted(CSS.glob('*.css')):
            text = re.sub(r'/\*.*?\*/', '', path.read_text(encoding='utf-8'), flags=re.S)
            for selectors, body in re.findall(r'([^{}]+)\{([^{}]*)\}', text):
                if re.search(r'break-inside\s*:\s*avoid', body):
                    for selector in selectors.split(','):
                        with self.subTest(file=path.name, selector=selector.strip()):
                            self.assertRegex(selector.strip(), self.SMALL)

    def test_totals_keep_their_width_on_the_customers_phone(self):
        # على الجوال خلايا الجدول flex، فكان التذييل يقف بجانب الإجماليات ويضيّقها
        css = (CSS / 'public_document.css').read_text(encoding='utf-8')
        self.assertRegex(css, r'td\.print-end-cell\s*\{[^}]*display:\s*block')
