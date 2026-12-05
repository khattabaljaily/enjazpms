"""
اختبار خطاب 2026-12-05 — KT-11: نص الاستثناء التقني كان يصل للمستخدم، مثل
`حدث خطأ غير متوقع: (1264, "Out of range value for column 'quantity' at row 1")`.

1) فحص ساكن دائم لكل الكود: لا معالج `except Exception` يعيد نص استثنائه في ردّ أو رسالة للمستخدم إلا عبر
   public_error (فأي كود جديد بالنمط القديم يُسقط الاختبار).
2) تجربة حية: خطأ قاعدة بيانات أثناء حفظ فاتورة يصل للمستخدم رسالة فصحى، والتفصيل في السجل.
فشل قبل الإصلاح.
"""
import ast
import json
import pathlib
from unittest import mock

from django.conf import settings
from django.db import DataError
from django.urls import reverse

from apps.core.errors import GENERIC, public_error
from apps.core.test_utils import TenantTestCase, make_customer, make_item

# مواضع مقصودة: الرسالة لا تصل إلى مستخدم بشري
ALLOWED = {
    'ai/data_tools.py',          # تُعاد إلى نموذج الذكاء الاصطناعي ليعدّل استعلامه
    'sync_engine/transport.py',  # اتصال داخلي بين الفرع والمركز، يُسجَّل ولا يُعرض
}
SINKS = {'JsonResponse', '_json_error', 'json_error', 'HttpResponse', 'error', 'warning', 'Response', 'render'}


def is_logger_call(call):
    """logger.error(...) / logging.getLogger(x).error(...): التسجيل في السجل مقصود وليس ردّاً للمستخدم."""
    if not isinstance(call.func, ast.Attribute):
        return False
    owner = call.func.value
    if isinstance(owner, ast.Name):
        return 'log' in owner.id.lower()
    if isinstance(owner, ast.Call):
        return getattr(owner.func, 'attr', getattr(owner.func, 'id', '')) == 'getLogger'
    return False


def leaking_handlers():
    root = pathlib.Path(settings.BASE_DIR) / 'apps'
    found = []
    for f in sorted(root.rglob('*.py')):
        rel = str(f.relative_to(root))
        if f.name.startswith('tests') or '/migrations/' in rel or rel in ALLOWED or '/management/' in rel:
            continue
        tree = ast.parse(f.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.ExceptHandler) and node.name):
                continue
            t = node.type
            names = t.elts if isinstance(t, ast.Tuple) else [t]
            if t is not None and not any(getattr(n, 'id', getattr(n, 'attr', '')) in ('Exception', 'BaseException')
                                         for n in names):
                continue
            for sub in node.body:
                for n in ast.walk(sub):
                    if isinstance(n, ast.Call) and getattr(n.func, 'id', '') == 'public_error':
                        continue
                    target = None
                    if isinstance(n, ast.Return) and n.value is not None:
                        target = n.value
                    elif isinstance(n, ast.Call):
                        fn = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, 'id', '')
                        if fn in SINKS and not is_logger_call(n):
                            target = n
                    if target is None:
                        continue
                    # اسم الاستثناء مستخدم خارج public_error(...)؟
                    safe_ids = {id(x) for c in ast.walk(target) if isinstance(c, ast.Call)
                                and getattr(c.func, 'id', '') == 'public_error' for x in ast.walk(c)}
                    if any(isinstance(x, ast.Name) and x.id == node.name and id(x) not in safe_ids
                           for x in ast.walk(target)):
                        found.append(f'{rel}:{n.lineno}')
    return sorted(set(found))


class NoTechnicalErrorTextTests(TenantTestCase):
    def test_no_handler_returns_raw_exception_text(self):
        self.assertEqual(leaking_handlers(), [])

    def test_public_error_rules(self):
        self.assertEqual(public_error(ValueError('الكمية يجب أن تكون أكبر من الصفر.')),
                         'الكمية يجب أن تكون أكبر من الصفر.')
        for technical in (DataError(1264, "Out of range value for column 'quantity' at row 1"),
                          Exception('Item matching query does not exist.'),
                          ValueError("بيانات الدفعة غير صالحة: [<class 'decimal.ConversionSyntax'>]"),
                          KeyError('amount'), TypeError("'NoneType' object is not subscriptable")):
            with self.assertLogs('apps.errors', level='ERROR'):
                self.assertEqual(public_error(technical), GENERIC, repr(technical))

    def test_database_error_while_saving_invoice_is_a_clear_message(self):
        item = make_item(self.tenant, name='صنف الخطأ', cost_price='10', selling_price='20')
        self.set_quantity(item, self.default_stock, 50)
        customer = make_customer(self.tenant, name='عميل الخطأ', credit_limit='1000')
        boom = DataError(1264, "Out of range value for column 'quantity' at row 1")
        with mock.patch('apps.sales.views.confirm_sale_invoice', side_effect=boom), \
                self.assertLogs('apps.errors', level='ERROR'):
            resp = self.client.post(reverse('sales:invoice_create'), json.dumps({
                'action': 'confirm', 'header': {'customer_id': customer.pk, 'stock_id': self.default_stock.pk,
                                                'payment_method': 'cash', 'invoice_date': '2026-12-05'},
                'lines': [{'item_id': item.pk, 'quantity': 1, 'unit_price': '20'}]}), content_type='application/json')
        message = resp.json()['message']
        self.assertEqual(message, GENERIC)
        for marker in ('column', '1264', 'Out of range', 'quantity'):
            self.assertNotIn(marker, message)


class NoExceptionTextInFStringsTests(TenantTestCase):
    """المراجع الثاني: الفحص الأول يقتصر على `except Exception`؛ و`except (KeyError, ValueError) as exc` مع
    f'...{exc}' كان يمرر نص الاستثناء أيضاً (المزامنة، والاستيراد، ودفعات المناديب)."""
    ALLOWED_LINES = (
        'ai/data_tools.py',                 # يُعاد إلى نموذج الذكاء الاصطناعي
        'sync/views.py: rejected: {exc}',   # ChangeRejected رسائل كتبها النظام نفسه
    )

    def test_no_raw_exception_in_fstrings(self):
        import re as _re
        root = pathlib.Path(settings.BASE_DIR) / 'apps'
        hits = []
        for f in root.rglob('*.py'):
            rel = str(f.relative_to(root))
            if f.name.startswith('tests') or '/migrations/' in rel or '/management/' in rel:
                continue
            for line in f.read_text(encoding='utf-8').splitlines():
                if _re.search(r"f['\"][^'\"]*\{(exc|e|ex)\}", line) and not _re.search(r'log(ger|ging)?\.|print\(', line):
                    key = f'{rel}: {line.strip()}'
                    if not any(a.split(': ')[0] == rel and (': ' not in a or a.split(': ', 1)[1] in line)
                               for a in self.ALLOWED_LINES):
                        hits.append(key[:120])
        self.assertEqual(hits, [])
