"""
اختبار خطاب 2026-12-05 — KT-28: حقن الصيغ في التصدير (CSV وExcel).

الكاشير يحفظ عميلاً اسمه =HYPERLINK(...) فيصدّر المالك «العملاء» وتصل الخلية صيغةً ينفّذها Excel.
الاختبار يزرع اسماً معادياً في كل كيان يظهر في التصدير، ثم يفتح **كل رابط تصدير في النظام**
(تُجمع من جدول الروابط نفسه، فرابط تصدير جديد يدخل الاختبار تلقائياً) ويتأكد أن لا خلية
تبدأ بمحرف صيغة إلا أن تكون رقماً صالحاً. وقوالب الاستيراد (Excel) تُفحص كذلك: أسماء التصنيفات
والوحدات تُكتب فيها، وopenpyxl يحفظ النص الذي يبدأ بـ= صيغةً حقيقية.
فشل قبل الإصلاح.
"""
import csv
import io
import json
import re
from decimal import Decimal

from django.urls import get_resolver, reverse
from django.utils import timezone

from apps.core.io_utils import neutralize_formula
from apps.core.test_utils import (TenantTestCase, make_bank_account, make_customer, make_item, make_supplier,
                                  make_treasury)

EVIL = '=HYPERLINK("http://evil.example/x","اضغط")'
FORMULA_START = ('=', '+', '-', '@', '\t', '\r')
PLAIN_NUMBER = re.compile(r'^[+-]?(\d{1,3}(,\d{3})+(\.\d*)?|\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?%?$')


def export_url_names():
    """كل روابط التصدير والقوالب بلا معاملات في الرابط، من جدول الروابط نفسه."""
    found = []

    def walk(resolver, ns):
        for p in resolver.url_patterns:
            if hasattr(p, 'url_patterns'):
                walk(p, f'{ns}:{p.namespace}' if (ns and p.namespace) else (p.namespace or ns))
            else:
                name = p.name or ''
                if p.pattern.regex.groups:
                    continue
                if 'export' in name or name.endswith('template') or name.endswith('template_api'):
                    found.append(f'{ns}:{name}' if ns else name)
    walk(get_resolver(), '')
    return sorted(set(found))


def dangerous(value):
    return isinstance(value, str) and value.startswith(FORMULA_START) and not PLAIN_NUMBER.match(value.strip())


class NeutralizeFormulaUnitTests(TenantTestCase):
    def test_rules(self):
        self.assertEqual(neutralize_formula(EVIL), "'" + EVIL)
        for safe in ('-50.00', '-1,000.00', '+249912345678', '12%', 'نص عادي', '', None, 5, Decimal('-3')):
            self.assertEqual(neutralize_formula(safe), safe)
        for bad in ('@SUM(A1)', '+1+cmd', '-2+3', '\tx', '=1'):
            self.assertTrue(neutralize_formula(bad).startswith("'"), bad)


class ExportFormulaInjectionTests(TenantTestCase):
    subscription_plan = 'pro'
    version_type = 'multi_stock'

    def setUp(self):
        super().setUp()
        from apps.expenses.models import Expense, ExpenseCategory
        from apps.items.models import Category
        from apps.treasury.models import Treasury
        Treasury.objects.filter(pk=self.default_treasury.pk).update(current_balance=Decimal('100000'))
        self.category = Category.objects.create(tenant=self.tenant, name=EVIL + ' تصنيف')
        self.item = make_item(self.tenant, name=EVIL + ' صنف', cost_price='10', selling_price='20',
                              category=self.category)
        self.set_quantity(self.item, self.default_stock, 100)
        self.customer = make_customer(self.tenant, name=EVIL + ' عميل', credit_limit='100000', phone='+1+cmd')
        self.supplier = make_supplier(self.tenant, name=EVIL + ' مورد', credit_limit='100000')
        make_treasury(self.tenant, name=EVIL + ' خزينة')
        self.bank = make_bank_account(self.tenant, name=EVIL + ' بنك', current_balance='100')
        from apps.core.models import TenantCapabilities
        TenantCapabilities.objects.update_or_create(tenant=self.tenant, defaults={'has_agents_module': True})
        from apps.core.test_utils import make_agent
        make_agent(self.tenant, name=EVIL + ' مندوب')
        self.user.first_name = EVIL
        self.user.save(update_fields=['first_name'])
        today = timezone.localdate().isoformat()

        # بيع آجل ودفعة عليه، وشراء، ومصروف: كلها بملاحظات معادية
        resp = self.client.post(reverse('sales:invoice_create'), json.dumps({'action': 'confirm', 'header': {
            'customer_id': self.customer.pk, 'stock_id': self.default_stock.pk, 'payment_method': 'credit',
            'invoice_date': today, 'due_date': today, 'notes': EVIL},
            'lines': [{'item_id': self.item.pk, 'quantity': 2, 'unit_price': '20'}]}), content_type='application/json')
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        from apps.sales.models import SaleInvoice
        invoice = SaleInvoice.objects.get(tenant=self.tenant)
        resp = self.client.post(reverse('sales:record_payment', args=[invoice.pk]), json.dumps(
            {'amount': '10', 'method': 'cash', 'date': today, 'notes': EVIL, 'reference': EVIL}),
            content_type='application/json')
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        resp = self.client.post(reverse('purchases:order_create'), json.dumps({'action': 'confirm', 'header': {
            'supplier_id': self.supplier.pk, 'stock_id': self.default_stock.pk, 'payment_method': 'cash',
            'invoice_date': today, 'notes': EVIL},
            'lines': [{'item_id': self.item.pk, 'quantity': 3, 'unit_cost': '10'}]}), content_type='application/json')
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        cat = ExpenseCategory.objects.create(tenant=self.tenant, name=EVIL + ' مصروفات')
        expense = Expense.objects.create(tenant=self.tenant, category=cat, description=EVIL, amount=Decimal('5'),
                                         expense_date=timezone.localdate(), treasury=self.default_treasury,
                                         created_by=self.user)
        from apps.expenses.services import confirm_expense
        confirm_expense(expense, self.user)

    def params(self):
        year_start = timezone.localdate().replace(month=1, day=1).isoformat()
        today = timezone.localdate().isoformat()
        return {'date_from': year_start, 'date_to': today, 'start_date': year_start, 'end_date': today,
                'from': year_start, 'to': today, 'customer_id': self.customer.pk, 'customer': self.customer.pk,
                'supplier_id': self.supplier.pk, 'supplier': self.supplier.pk, 'item_id': self.item.pk,
                'item': self.item.pk, 'stock_id': self.default_stock.pk, 'treasury_id': self.default_treasury.pk,
                'bank_account_id': self.bank.pk,
                'format': 'csv'}

    @staticmethod
    def cells(resp):
        body = b''.join(resp.streaming_content) if resp.streaming else resp.content
        ctype = resp.get('Content-Type', '')
        if 'spreadsheetml' in ctype or body[:2] == b'PK':
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(body))   # بلا data_only: نرى الصيغ كما حُفظت
            for ws in wb.worksheets:
                for row in ws.iter_rows():
                    for cell in row:
                        # في Excel الخطر نوع الخلية «صيغة»؛ النص المحفوظ نصاً يُعرض ولا يُنفَّذ ولو بدأ بـ=
                        if cell.data_type == 'f':
                            yield 'xlsx', f'[صيغة] {cell.value}'
                        elif isinstance(cell.value, str):
                            yield 'xlsx', cell.value
            return
        if 'csv' in ctype:
            for row in csv.reader(io.StringIO(body.decode('utf-8-sig'))):
                for value in row:
                    yield 'csv', value

    def test_no_export_or_template_carries_a_live_formula(self):
        names = export_url_names()
        self.assertGreater(len(names), 40, names)
        checked, with_evil, problems, not_ok = [], [], [], []
        self.client.raise_request_exception = False   # نجمع كل أخطاء 500 بدل التوقف عند أولها
        for name in names:
            resp = self.client.get(reverse(name), self.params())
            if resp.status_code != 200:
                not_ok.append(f'{name}={resp.status_code}')
                continue
            cells = list(self.cells(resp))
            if not cells:
                not_ok.append(f'{name}=ليس ملف CSV/Excel')
                continue
            checked.append(name)
            if any('evil.example' in c for _k, c in cells):
                with_evil.append(name)
            problems += [f'{name}: {c[:60]}' for k, c in cells
                         if c.startswith('[صيغة]') or (k == 'csv' and dangerous(c))]
        if __import__('os').environ.get('KT_VERBOSE'):
            print(f'\nفُحص {len(checked)}، ووصل الاسم المعادي إلى {len(with_evil)}، وغير المفحوص: {not_ok}')
        crashed = [n for n in not_ok if n.endswith('=500')]
        self.assertEqual(crashed, [], 'روابط تصدير تعطي خطأ 500')
        self.assertEqual(problems, [], f'خلايا صيغ حية في التصدير ({len(problems)})')
        # ضابط التجربة: الاسم المعادي وصل فعلاً إلى التصدير الأساسي، فالنجاح ليس لغياب البيانات
        for must in ('customers:export_api', 'suppliers:export_api', 'items:export_api', 'agents:export_api',
                     'bank_accounts:reports:balances_report_export', 'data_import:product_template',
                     'reports:customer_balances_export', 'reports:by_customer_report_export'):
            self.assertIn(must, with_evil, f'لم يصل الاسم المعادي إلى {must}؛ المفحوص: {checked}; غير 200: {not_ok}')
        # تقارير النمط المركزي الثلاثة (404 هنا بالقصد) تُفحص في CentralExportFormulaTests
        central = {'purchases:reports:central_purchases_report_export',
                   'stocks:reports:shipment_differences_report_export',
                   'stocks:reports:shipments_in_transit_report_export'}
        self.assertEqual([n for n in not_ok if n.split('=')[0] not in central], [], 'روابط تصدير لم تُفحص')


class CentralExportFormulaTests(TenantTestCase):
    """تقارير النمط المركزي (نسخة المؤسسات، الشراء الهجين): تُكتب بالكاتب الآمن نفسه."""
    version_type = 'multi_branch'
    subscription_plan = 'enterprise'

    def test_central_exports_have_no_live_formula(self):
        from apps.core.models import TenantCapabilities
        TenantCapabilities.objects.update_or_create(tenant=self.tenant, defaults={'has_central_warehouse': True})
        self.tenant.purchasing_mode = 'hybrid'
        self.tenant.save(update_fields=['purchasing_mode'])
        make_supplier(self.tenant, name=EVIL + ' مورد مركزي')
        for name in ('purchases:reports:central_purchases_report_export',
                     'stocks:reports:shipment_differences_report_export',
                     'stocks:reports:shipments_in_transit_report_export'):
            resp = self.client.get(reverse(name))
            self.assertEqual(resp.status_code, 200, name)
            cells = list(ExportFormulaInjectionTests.cells(resp))
            self.assertTrue(cells, name)
            self.assertEqual([c for _k, c in cells if dangerous(c)], [], name)
