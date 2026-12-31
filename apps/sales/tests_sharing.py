"""حفظ الفاتورة PDF ورابط العميل العام ورسالة واتساب."""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import timedelta
from unittest import mock

from django.conf import settings as django_settings
from django.core import signing
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.core import pdf
from apps.core.constants import DEFAULT_COUNTRY
from apps.core.models import Settings, Tenant
from apps.core.phones import international
from apps.core.test_utils import TenantTestCase, make_customer
from apps.sales import sharing
from apps.sales.models import CustomerLedger, SaleInvoice, SaleQuote
from apps.sales.reports import SalesReportGenerator


class HungBrowserTests(SimpleTestCase):
    @unittest.skipIf(os.name == 'nt', 'يستخدم سكربت شل')
    def test_a_hung_browser_is_stopped_with_its_children(self):
        with tempfile.TemporaryDirectory() as tmp:
            browser, child = os.path.join(tmp, 'browser'), os.path.join(tmp, 'child')
            with open(browser, 'w') as fh:
                fh.write(f'#!/bin/sh\nsleep 60 &\necho $! > {child}\nwait\n')
            os.chmod(browser, 0o755)
            started = time.monotonic()
            with mock.patch.object(pdf, 'TIMEOUT', 1), mock.patch.object(pdf, 'browser_path', return_value=browser), \
                    self.assertLogs('apps.core.pdf', 'ERROR'), self.assertRaises(pdf.PdfError):
                pdf.html_to_pdf('<html><head></head><body></body></html>')
            self.assertLess(time.monotonic() - started, 10)
            pid = int(open(child).read())
            for _ in range(50):
                state = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout.strip()
                if not state or state.startswith('Z'):
                    break
                time.sleep(0.1)
            self.assertTrue(not state or state.startswith('Z'), state)


class WindowsBrowserTests(SimpleTestCase):
    """كخدمة ويندوز قد يخرج المتصفح دون ملف؛ تُجرَّب الطريقة التالية وتُحفظ الناجحة."""

    def test_falls_back_and_remembers_the_working_way(self):
        used = []

        def run(command, tmp):
            used.append((command[0], '--no-sandbox' in command))
            if command[0] == 'chrome' or '--no-sandbox' not in command:
                return 1002, b''
            target = next(c.split('=', 1)[1] for c in command if c.startswith('--print-to-pdf='))
            with open(target, 'wb') as fh:
                fh.write(b'%PDF-1.4 ok %%EOF')
            return 0, b''

        real = [('edge', ('--do-not-de-elevate',)), ('edge', ('--do-not-de-elevate', '--no-sandbox'))]
        with mock.patch.object(pdf, '_attempts', return_value=real), mock.patch.object(pdf, '_run_browser', run), \
                self.assertLogs('apps.core.pdf', 'ERROR'):
            self.assertTrue(pdf.html_to_pdf('<html><head></head></html>').startswith(b'%PDF'))
        self.assertEqual(used, [('edge', False), ('edge', True)])

    def test_order_on_windows(self):
        with mock.patch.object(pdf.os, 'name', 'nt'), mock.patch.object(pdf, 'browser_paths', return_value=['edge', 'chrome']), \
                mock.patch.dict(pdf._working, clear=True):
            self.assertEqual([(b, '--no-sandbox' in e) for b, e in pdf._attempts()],
                             [('edge', False), ('edge', True), ('chrome', False), ('chrome', True)])
            pdf._working['option'] = pdf._attempts()[1]
            self.assertEqual(pdf._attempts()[0], pdf._working['option'])

    def test_a_shop_computer_without_chrome_gets_a_clear_message(self):
        with mock.patch.object(pdf.os, 'name', 'nt'), mock.patch.object(pdf, 'browser_paths') as paths:
            paths.return_value = [r'C:\Edge\msedge.exe']
            self.assertIn('Google Chrome', pdf._failure_message())
            paths.return_value = [r'C:\Chrome\chrome.exe', r'C:\Edge\msedge.exe']
            self.assertNotIn('Chrome', pdf._failure_message())
        self.assertNotIn('Chrome', pdf._failure_message())

    @unittest.skipIf(os.name == 'nt', 'لينكس')
    def test_the_server_never_runs_without_the_sandbox(self):
        with mock.patch.object(pdf, 'browser_paths', return_value=['chrome', 'edge']):
            self.assertEqual(pdf._attempts(), [('chrome', ())])


class PhoneTests(SimpleTestCase):
    def test_numbers(self):
        cases = [
            ('0912345678', DEFAULT_COUNTRY, '249912345678'), ('912345678', DEFAULT_COUNTRY, '249912345678'),
            ('+249 91 234 5678', DEFAULT_COUNTRY, '249912345678'), ('00249912345678', DEFAULT_COUNTRY, '249912345678'),
            ('249912345678', DEFAULT_COUNTRY, '249912345678'), ('٠٩١٢٣٤٥٦٧٨', DEFAULT_COUNTRY, '249912345678'),
            ('0912345678 / 0123456789', DEFAULT_COUNTRY, '249912345678'), ('+97433112233', DEFAULT_COUNTRY, '97433112233'),
            ('33112233', 'قطر', '97433112233'), ('97412345', 'قطر', '97497412345'),
            ('01012345678', 'مصر', '201012345678'), ('0501234567', 'المملكة العربية السعودية', '966501234567'),
            ('123', DEFAULT_COUNTRY, ''), ('', DEFAULT_COUNTRY, ''), ('لا يوجد', DEFAULT_COUNTRY, ''), ('0912345678', 'بلد آخر', ''),
        ]
        for phone, country, expected in cases:
            with self.subTest(phone=phone, country=country):
                self.assertEqual(international(phone, country), expected)


class SelfContainedTests(SimpleTestCase):
    def test_no_scripts_no_outside_files(self):
        html = ('<html><head><link rel="stylesheet" href="/static/css/print_invoice.css?v=1">'
                '<link rel="stylesheet" href="https://x.test/a.css"></head><body><script>alert(1)</script>'
                '<img src="/media/../PROJECT/settings.py"><img src="/static/../manage.py">'
                '<img src="/static/favicon/favicon.png"></body></html>')
        out = pdf.self_contained(html)
        self.assertNotIn('<script', out)
        self.assertNotIn('x.test', out)
        self.assertIn('.print-doc', out)
        self.assertIn("default-src 'none'", out)
        self.assertEqual(out.count('data:image/png;base64,'), 1)
        self.assertIsNone(pdf._local_file('/media/../PROJECT/settings.py'))
        self.assertIsNone(pdf._local_file('/static/%2e%2e/manage.py'))

    def test_imported_fonts_are_embedded_once(self):
        html = '<html><head>' + ''.join(f'<link rel="stylesheet" href="/static/{path}">' for path in (
            'css/store_price_list.css', 'vendor/fonts/cairo.css', 'vendor/bootstrap-5.3.0/bootstrap.rtl.min.css')) + '</head></html>'
        out = pdf.self_contained(html)
        self.assertIn('url("data:font/ttf;base64,', out)
        self.assertIn('data:image/svg+xml', out)         # أيقونات مضمّنة أصلاً لا تُمس
        self.assertNotIn('url("data:,")', out)

    @unittest.skipUnless(pdf.browser_path(), 'لا يوجد متصفح على الجهاز')
    def test_works_with_the_limited_path_of_the_service(self):
        code = ("import django; from django.conf import settings; settings.configure(STATIC_URL='/static/', MEDIA_URL='/media/'); "
                "from apps.core import pdf; print(pdf.html_to_pdf('<html><head></head><body>x</body></html>')[:4])")
        done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=60,
                              cwd=django_settings.BASE_DIR, env={'PATH': os.path.dirname(sys.executable)})
        self.assertIn('%PDF', done.stdout, done.stderr[-500:])

    def test_filename(self):
        self.assertEqual(pdf.safe_filename('فاتورة 1/2: "س"\r\n'), 'فاتورة 1-2- -س')
        header = pdf.pdf_response(b'%PDF', 'فاتورة INV-1 - محمد')['Content-Disposition']
        self.assertIn('filename="INV-1.pdf"', header)
        self.assertIn("filename*=UTF-8''%D9%81", header)


class SharingBase(TenantTestCase):
    def setUp(self):
        super().setUp()
        Tenant.objects.filter(pk=self.tenant.pk).update(country=DEFAULT_COUNTRY)
        self.tenant.refresh_from_db()
        self.customer = make_customer(self.tenant, name='محمد أحمد')
        self.invoice = self.make_invoice()

    def make_invoice(self, **extra):
        values = dict(tenant=self.tenant, stock=self.default_stock, customer=self.customer, status='confirmed',
                      invoice_number='INV-77', invoice_date=timezone.localdate(), grand_total='1500')
        values.update(extra)
        return SaleInvoice.objects.create(**values)

    def url(self, name='public_document', invoice=None):
        return sharing.InvoiceDocument(invoice or self.invoice).url().replace('https://pms.enjaztechnology.com', '') + ('pdf/' if name.endswith('_pdf') else '')


class PublicLinkTests(SharingBase):
    def setUp(self):
        super().setUp()
        self.client.logout()

    def test_opens_without_login_with_save_button(self):
        r = self.client.get(self.url())
        self.assertContains(r, 'INV-77')
        self.assertContains(r, 'حفظ PDF')
        self.assertContains(r, self.url('public_document_pdf').split('.')[0])
        self.assertIn('noindex', r['X-Robots-Tag'])
        self.assertIn('no-store', r['Cache-Control'])

    def test_valid_for_30_days_only(self):
        now = signing.time.time()
        token = sharing._signer.sign(str(self.invoice.pk))
        for days, status in ((29, 200), (31, 410)):
            with mock.patch('django.core.signing.time.time', return_value=now + days * 86400):
                self.assertEqual(self.client.get(reverse('public_document', args=[token])).status_code, status)
                if status == 410:
                    self.assertEqual(self.client.get(reverse('public_document_pdf', args=[token])).status_code, 410)

    def test_changed_token_is_refused(self):
        other = self.make_invoice(invoice_number='INV-78')
        _, stamp, sig = sharing._signer.sign(str(self.invoice.pk)).split('.')
        for token in (f'{other.pk}.{stamp}.{sig}', f'{self.invoice.pk}.{stamp}.x', 'abc', str(self.invoice.pk)):
            for name in ('public_document', 'public_document_pdf'):
                self.assertEqual(self.client.get(reverse(name, args=[token])).status_code, 404)

    def test_draft_and_cancelled_not_shown(self):
        for status in ('draft', 'cancelled', 'pending_delivery'):
            SaleInvoice.objects.filter(pk=self.invoice.pk).update(status=status)
            r = self.client.get(self.url())
            self.assertNotContains(r, 'INV-77', status_code=410)

    def test_opens_when_subscription_ended_or_other_user_signed_in(self):
        Tenant.objects.filter(pk=self.tenant.pk).update(subscription_expires=timezone.localdate() - timedelta(days=5))
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.url()).status_code, 200)

    @mock.patch('apps.sales.sharing.html_to_pdf', return_value=b'%PDF-x')
    def test_pdf_download_and_limit(self, _):
        with mock.patch('apps.sales.share_views.PUBLIC_PDF_LIMIT', 1), \
                mock.patch('apps.core.ratelimit.client_ip', return_value='41.1.1.1'):
            r = self.client.get(self.url('public_document_pdf'))
            self.assertEqual((r.status_code, r['Content-Type']), (200, 'application/pdf'))
            self.assertTrue(r['Content-Disposition'].startswith('attachment'))
            self.assertEqual(self.client.get(self.url('public_document_pdf')).status_code, 429)


class StaffTests(SharingBase):
    def post(self, phone):
        return self.client.post(reverse('sales:invoice_whatsapp', args=[self.invoice.pk]),
                                json.dumps({'phone': phone}), content_type='application/json')

    def test_message_and_link(self):
        data = self.client.get(reverse('sales:invoice_whatsapp', args=[self.invoice.pk])).json()
        for part in ('محمد أحمد', 'INV-77', '1,500.00', self.tenant.name):
            self.assertIn(part, data['message'])
        self.assertNotIn('{', data['message'])
        link = re.search(r'http://testserver(/i/\S+)', data['message']).group(1)
        self.client.logout()
        self.assertEqual(self.client.get(link).status_code, 200)

    def test_phone_saved_once_and_never_replaced(self):
        self.assertEqual(self.post('12').status_code, 400)
        self.assertEqual(self.post('0912345678').json(), {'success': True, 'phone': '249912345678', 'saved': True})
        self.assertFalse(self.post('0999999999').json()['saved'])
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.phone, '+249912345678')

    def test_custom_message_from_settings(self):
        url = reverse('core:tenant_settings_update_api')
        def save(text):
            r = self.client.post(url, json.dumps({'section': 'system', 'data': {'whatsapp_invoice_message': text}}),
                                 content_type='application/json')
            self.assertEqual(r.status_code, 200)
            return sharing.InvoiceDocument(SaleInvoice.objects.get(pk=self.invoice.pk)).message('LINK')
        self.assertEqual(save('شكراً {اسم العميل}'), 'شكراً محمد أحمد\nLINK')
        self.assertIn('السلام عليكم', save(''))
        self.assertNotIn(sharing.InvoiceDocument.message_key, Settings.objects.get(tenant=self.tenant).custom_settings)

    def test_draft_cannot_be_sent(self):
        SaleInvoice.objects.filter(pk=self.invoice.pk).update(status='draft')
        self.assertEqual(self.client.get(reverse('sales:invoice_whatsapp', args=[self.invoice.pk])).status_code, 400)

    def test_other_tenant_and_no_permission(self):
        self.client.force_login(User.objects.create_user(username='cashier-x', password='x', tenant=self.tenant))
        for name in ('invoice_pdf', 'invoice_whatsapp'):
            self.assertNotEqual(self.client.get(reverse(f'sales:{name}', args=[self.invoice.pk])).status_code, 200)
        other = Tenant.objects.create(name='آخر', business_type=self.tenant.business_type,
                                      terms_version=self.tenant.terms_version, terms_accepted_at=timezone.now())
        self.client.force_login(User.objects.create_user(username='other-x', password='x', tenant=other, is_tenant_admin=True))
        for name in ('invoice_pdf', 'invoice_whatsapp'):
            self.assertEqual(self.client.get(reverse(f'sales:{name}', args=[self.invoice.pk])).status_code, 404)

    @override_settings(PDF_BROWSER_PATH='/nonexistent')
    def test_clear_message_without_browser(self):
        r = self.client.get(reverse('sales:invoice_pdf', args=[self.invoice.pk]))
        self.assertEqual(r.status_code, 503)
        self.assertIn('زر الطباعة', r.json()['message'])

    @unittest.skipUnless(pdf.browser_path(), 'لا يوجد متصفح على هذا الجهاز')
    def test_real_pdf(self):
        r = self.client.get(reverse('sales:invoice_pdf', args=[self.invoice.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b'%PDF'))
        self.assertIn(b'/FontFile', r.content)


class QuoteAndStatementTests(SharingBase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.quote = SaleQuote.objects.create(
            tenant=self.tenant, stock=self.default_stock, customer=self.customer, status='sent',
            quote_number='QT-5', quote_date=self.today, grand_total='900')
        type(self.customer).objects.filter(pk=self.customer.pk).update(opening_balance='100')
        for days, amount, running in ((60, '500', '500'), (5, '-200', '300')):
            CustomerLedger.objects.create(
                tenant=self.tenant, customer=self.customer, entry_type='invoice', amount=amount,
                entry_date=self.today - timedelta(days=days), running_balance=running)
        self.customer.refresh_from_db()

    def statement(self, start=30, end=0):
        return sharing.StatementDocument(self.customer, self.today - timedelta(days=start), self.today - timedelta(days=end))

    def test_statement_counts_opening_balance(self):
        """100 افتتاحي + 500 قبل الفترة − 200 داخلها: كان الافتتاحي يسقط إن وُجدت قيود سابقة."""
        summary = self.statement().report['summary']
        self.assertEqual((summary['opening_balance'], summary['closing_balance']), ('600.00', '400.00'))
        quiet = SalesReportGenerator(self.tenant, self.today, self.today).get_customer_statement(self.customer.pk)['summary']
        self.assertEqual((quiet['opening_balance'], quiet['closing_balance']), ('400.00', '400.00'))
        older = self.statement(start=90, end=30).report['summary']
        self.assertEqual((older['opening_balance'], older['closing_balance']), ('100.00', '600.00'))

    def test_statement_rows_add_up(self):
        """الفاتورة النقدية قيدان بالمرجع نفسه: كان الكشف يخفي الفاتورة ويعرض السداد وحده «تم التعديل»."""
        CustomerLedger.objects.filter(customer=self.customer).delete()
        def entry(kind, amount, ref, reversal=False, days=1):
            CustomerLedger.objects.create(
                tenant=self.tenant, customer=self.customer, entry_type=kind, amount=amount, is_reversal=reversal,
                entry_date=self.today - timedelta(days=days), reference_type='sale_invoice', reference_id=ref, running_balance=0)
        def rows():
            report = self.statement().report
            total = {k: float(v.replace(',', '')) for k, v in report['summary'].items()}
            self.assertEqual(total['opening_balance'] + total['total_debit'] - total['total_credit'], total['closing_balance'])
            return [(r['entry_type_key'], r['amount'], r['is_edited']) for r in report['data'][1:]], total
        entry('invoice', '250', 1); entry('payment', '-250', 1)                                      # نقدية
        entry('invoice', '90', 2); entry('payment', '-40', 2); entry('payment', '-30', 2)            # مختلطة بسدادين
        data, total = rows()
        self.assertEqual(data, [('invoice', '250.00', False), ('payment', '250.00', False), ('invoice', '90.00', False),
                                ('payment', '40.00', False), ('payment', '30.00', False)])
        self.assertEqual((total['total_debit'], total['total_credit'], total['closing_balance']), (340, 320, 120))
        entry('invoice', '-250', 1, True); entry('payment', '250', 1, True)                          # عُدّلت إلى 300
        entry('invoice', '300', 1); entry('payment', '-300', 1)
        data, total = rows()
        self.assertEqual(data[-2:], [('invoice', '300.00', True), ('payment', '300.00', True)])
        self.assertEqual((len(data), total['closing_balance']), (5, 120))
        entry('invoice', '-300', 1, True); entry('payment', '300', 1, True)                          # ثم أُلغيت: سطر واحد
        data, total = rows()
        self.assertEqual((len(data), total['total_debit'], total['closing_balance']), (4, 90, 120))
        entry('invoice', '500', 3, days=60); entry('invoice', '-500', 3, True); entry('invoice', '600', 3)  # تعديل فاتورة من فترة سابقة
        self.assertEqual(rows()[1]['closing_balance'], 720)

    def link(self, name, pk, query=''):
        data = self.client.get(reverse(f'sales:{name}', args=[pk]) + query).json()
        self.assertTrue(data['success'], data)
        return data['message'], re.search(r'http://testserver(/i/\S+)', data['message']).group(1)

    def test_quote_link(self):
        message, link = self.link('quote_whatsapp', self.quote.pk)
        self.assertIn('QT-5', message)
        self.client.logout()
        self.assertContains(self.client.get(link), 'QT-5')
        SaleQuote.objects.filter(pk=self.quote.pk).update(status='cancelled')
        self.assertEqual(self.client.get(link).status_code, 410)

    def test_statement_link_and_reminder(self):
        start = self.today - timedelta(days=30)
        message, link = self.link('statement_whatsapp', self.customer.pk, f'?start_date={start}&end_date={self.today}')
        self.assertIn('400.00', message)
        self.client.logout()
        r = self.client.get(link)
        self.assertContains(r, '400.00')
        self.assertContains(r, self.tenant.name)
        self.assertNotContains(r, 'sidebar')
        # من سدد كل ما عليه لا تصله رسالة تذكير
        CustomerLedger.objects.create(tenant=self.tenant, customer=self.customer, entry_type='payment', amount='-400',
                                      entry_date=self.today, running_balance='-100')
        self.assertIn('لا يوجد عليكم رصيد', self.statement().message('L'))

    def test_statement_of_other_tenant(self):
        other = Tenant.objects.create(name='آخر', business_type=self.tenant.business_type)
        stranger = make_customer(other, name='غريب')
        self.assertEqual(self.client.get(reverse('sales:statement_whatsapp', args=[stranger.pk])).status_code, 404)


class PagePdfTests(SharingBase):
    URL = '/reports/sales/customer-balances/?_pdf=1'

    @mock.patch('apps.core.pdf.html_to_pdf', return_value=b'%PDF-x')
    def test_report_pdf_has_print_date_and_name(self, render):
        r = self.client.get(self.URL)
        self.assertEqual(r['Content-Type'], 'application/pdf')
        self.assertIn(f'{timezone.localdate():%Y-%m-%d}.pdf', r['Content-Disposition'])
        self.assertIn('data-print-date="' + pdf.print_date(), render.call_args[0][0])

    @mock.patch('apps.core.pdf.html_to_pdf', return_value=b'%PDF-x')
    def test_permissions_apply_and_other_pages_unchanged(self, render):
        self.assertIn('text/html', self.client.get('/customers/?_pdf=1')['Content-Type'])
        self.client.force_login(User.objects.create_user(username='no-perm', password='x', tenant=self.tenant))
        self.assertNotEqual(self.client.get(self.URL)['Content-Type'], 'application/pdf')
        self.client.logout()
        self.assertEqual(self.client.get(self.URL).status_code, 302)
        render.assert_not_called()

    def test_every_print_button_has_a_pdf_button(self):
        """أي شاشة جديدة فيها زر طباعة بلا «حفظ PDF» تُفشل هذا الاختبار."""
        from pathlib import Path
        from django.conf import settings
        skip = {'order_print.html'}      # صفحة قديمة: رابطها يحوّل إلى تفاصيل الأمر
        missing = [str(f) for f in Path(settings.BASE_DIR, 'apps').rglob('templates/**/*.html')
                   if 'onclick="window.print()"' in (t := f.read_text(encoding='utf-8'))
                   and 'data-pdf-url' not in t and f.name not in skip]
        self.assertEqual(missing, [])

    def test_print_font_size_setting(self):
        """الحجم المختار يصل للشاشة المطبوعة ولمستند العميل، والعادي لا يغيّر شيئاً."""
        def save(value):
            self.client.post(reverse('core:tenant_settings_update_api'),
                             json.dumps({'section': 'system', 'data': {'print_font_size': value}}),
                             content_type='application/json')
        pages = ('/reports/sales/customer-balances/', reverse('sales:invoice_detail', args=[self.invoice.pk]), self.url())
        for value, css in (('normal', None), ('large', 'zoom:1.15'), ('9; } body {', 'zoom:1.15'), ('normal', None)):
            save(value)
            for page in pages:
                with self.subTest(value=value, page=page):
                    html = self.client.get(page).content.decode()
                    self.assertIn(css, html) if css else self.assertNotIn('zoom:1', html)
        self.assertContains(self.client.get(reverse('core:tenant_settings')), 'name="print_font_size"')

    def test_wide_tables_do_not_grow_past_the_paper(self):
        from apps.core import print_size
        from apps.core.models import Settings
        settings_obj, _ = Settings.objects.get_or_create(tenant=self.tenant)
        for value, (_, scale) in print_size.SIZES.items():
            with self.subTest(value=value):
                print_size.update(settings_obj, {print_size.KEY: value})
                settings_obj.save()
                css = print_size.print_css(self.tenant)
                if scale == 1:
                    self.assertEqual(css, '')
                    continue
                self.assertEqual(css.count('{'), css.count('}'))
                caps = [float(v) for v in re.findall(r'nth-child\([78]\)\)\{zoom:([\d.]+)', css)]
                self.assertLessEqual(scale * caps[0], 1.151)
                self.assertLessEqual(scale * caps[1], 1.001)
