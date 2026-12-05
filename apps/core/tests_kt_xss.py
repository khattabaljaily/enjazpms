"""
اختبار خطاب 2026-12-05 — KT-01: نص المستخدم يُنفَّذ كوداً عند المالك.

أُعيدت حية بمسارين: (1) مستخدم بلا أي صلاحية يضع في اسمه «</script><script>…» فيُنفَّذ في صفحة صلاحيات المالك،
(2) صنف بهذا الاسم يُنفَّذ في صفحة تعديل أي فاتورة تحتويه. السبب `json.dumps(...)` ثم `|safe` داخل <script>.
"""
import json
import pathlib
import re

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.core.templatetags.permission_tags import js_json
from apps.core.test_utils import TenantTestCase, make_customer, make_item

PAYLOAD = '</script><script>window.KT_XSS=1</script>'
# |safe المسموح الوحيد: رمز QR يولّده النظام نفسه من رابط التحقق (لا نص مستخدم فيه)
ALLOWED_SAFE = ('verify_qr|safe',)


class NoUnsafeFilterInTemplatesTests(SimpleTestCase):
    def test_no_safe_filter_on_user_data_anywhere(self):
        root = pathlib.Path(settings.BASE_DIR)
        offenders = []
        for path in list(root.glob('apps/**/*.html')) + list(root.glob('templates/**/*.html')):
            if '.env' in path.parts or 'node_modules' in path.parts:
                continue
            for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
                if re.search(r'\|\s*safe\b', line) and not any(a in line for a in ALLOWED_SAFE):
                    offenders.append(f'{path.relative_to(root)}:{number}')
        self.assertFalse(offenders, 'استعمل |js_json داخل <script> لا |safe: ' + ', '.join(offenders))

    def test_no_autoescape_off_blocks(self):
        root = pathlib.Path(settings.BASE_DIR)
        hits = [str(p.relative_to(root)) for p in list(root.glob('apps/**/*.html')) + list(root.glob('templates/**/*.html'))
                if '.env' not in p.parts and 'autoescape off' in p.read_text(encoding='utf-8')]
        self.assertFalse(hits, hits)


class JsJsonFilterTests(SimpleTestCase):
    def test_hostile_text_cannot_close_the_script_and_stays_valid_json(self):
        data = {'name': PAYLOAD, 'amp': 'a&b', 'ls': 'x\u2028y\u2029z', 'ar': 'مرحبا'}
        out = js_json(json.dumps(data, ensure_ascii=False))
        for bad in ('<', '>', '&', '\u2028', '\u2029'):
            self.assertNotIn(bad, str(out))
        self.assertEqual(json.loads(str(out)), data, 'البيانات تعود كما كانت عند قراءتها في المتصفح')

    def test_non_string_values_are_encoded(self):
        self.assertEqual(json.loads(str(js_json([1, 'a<b']))), [1, 'a<b'])


class StoredPayloadDoesNotRunTests(TenantTestCase):
    subscription_plan = 'pro'

    def test_user_name_payload_not_raw_on_permission_groups_page(self):
        User.objects.create_user(username='mallory', password='x12345678', tenant=self.tenant,
                                 first_name=PAYLOAD, last_name='x')
        page = self.client.get(reverse('accounts:permission_group_list')).content.decode()
        self.assertNotIn(PAYLOAD, page)
        self.assertNotIn('<script>window.KT_XSS', page)
        self.assertIn('\\u003c/script\\u003e', page, 'النص موجود لكن مهرَّب')

    def test_item_name_payload_not_raw_on_invoice_edit_page(self):
        import json as _json
        from apps.sales.models import SaleInvoice
        item = make_item(self.tenant, name=PAYLOAD, cost_price='1', selling_price='2')
        from apps.stocks.models import StockQuantity
        StockQuantity.objects.update_or_create(tenant=self.tenant, item=item, stock=self.default_stock,
                                               defaults={'quantity': 5})
        customer = make_customer(self.tenant, name='عميل XSS')
        resp = self.client.post(reverse('sales:invoice_create'), _json.dumps({
            'action': 'save_draft',
            'header': {'customer_id': customer.pk, 'stock_id': self.default_stock.pk, 'payment_method': 'cash',
                       'invoice_date': '2026-12-05'},
            'lines': [{'item_id': item.pk, 'quantity': 1, 'unit_price': '2'}]}), content_type='application/json')
        self.assertEqual(resp.status_code, 200, resp.content.decode()[:200])
        inv = SaleInvoice.objects.filter(tenant=self.tenant).latest('pk')
        page = self.client.get(reverse('sales:invoice_edit', args=[inv.pk])).content.decode()
        self.assertNotIn(PAYLOAD, page)
        self.assertNotIn('<script>window.KT_XSS', page)
