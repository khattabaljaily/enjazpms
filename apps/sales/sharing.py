"""
مشاركة المستندات مع العميل (فاتورة، عرض سعر، كشف حساب): ملف PDF بتصميم الطباعة، ورابط عام يعمل 30 يوماً
بلا تسجيل دخول، ورسالة واتساب جاهزة.

الرابط موقَّع بمفتاح التطبيق ومؤرَّخ، فلا يمكن تخمين رابط مستند آخر ولا حاجة لحقل في قاعدة البيانات.
قيمة الرابط: 12 = فاتورة، q12 = عرض سعر، s12-20260101-20260131 = كشف حساب عميل لفترة.
"""
import re
from datetime import datetime
from decimal import Decimal

from django.conf import settings
from django.core import signing
from django.template.loader import render_to_string
from django.urls import reverse

from apps.core.constants import CURRENCY_AR
from apps.core.models import Settings as TenantSettings
from apps.core.pdf import html_to_pdf, print_date
from apps.core.templatetags.number_format import money

from .models import SaleInvoice, SaleQuote

LINK_DAYS = 30
MESSAGE_MAX = 1000

_signer = signing.TimestampSigner(sep='.', salt='sales.invoice.share')


class LinkExpired(Exception):
    pass


class SharedDocument:
    """مستند يُرسل للعميل. كل نوع يحدد قالبه ورسالته ومتى يجوز إرساله."""
    template = styles = message_key = default_message = ''
    title = ''
    unavailable = ''

    def __init__(self, obj, tenant, customer):
        self.obj, self.tenant, self.customer = obj, tenant, customer

    # يحددها كل نوع
    ref = number = ''
    shareable = False

    def amount(self):
        return self.obj.grand_total

    def context(self):
        return {}

    @property
    def heading(self):
        return f'{self.title} {self.number}'.strip()

    @property
    def filename(self):
        return f'{self.heading} - {self.customer.name}' if self.customer else self.heading

    def render_context(self):
        settings_obj, _ = TenantSettings.objects.get_or_create(tenant=self.tenant)
        return {'doc': self, 'tenant': self.tenant, 'settings_obj': settings_obj, **self.context()}

    def pdf(self):
        return html_to_pdf(render_to_string('sales/document_print_page.html', self.render_context()))

    def url(self, request=None):
        path = reverse('public_document', args=[_signer.sign(self.ref)])
        return request.build_absolute_uri(path) if request is not None else settings.PUBLIC_BASE_URL.rstrip('/') + path

    def message_text(self):
        return message_template(self.tenant, type(self))

    def message(self, link):
        text = self.message_text()
        if '{الرابط}' not in text:      # الرسالة بلا رابط لا توصل المستند
            text = text.rstrip() + '\n{الرابط}'
        amount = f'{money(self.amount())} {CURRENCY_AR.get(self.tenant.currency, self.tenant.currency)}'
        for key, value in (
            ('{اسم العميل}', self.customer.name if self.customer else ''),
            ('{رقم الفاتورة}', self.number), ('{رقم العرض}', self.number),
            ('{اسم المتجر}', self.tenant.name), ('{المبلغ}', amount), ('{الرصيد}', amount),
            ('{الرابط}', link),
        ):
            text = text.replace(key, value)
        return text.replace(' ،', '،')


class InvoiceDocument(SharedDocument):
    title = 'فاتورة'
    template, styles = 'sales/partials/print_invoice.html', 'css/print_invoice.css'
    message_key = 'whatsapp_invoice_message'
    default_message = ('السلام عليكم {اسم العميل}،\n'
                       'هذه فاتورتكم رقم {رقم الفاتورة} من {اسم المتجر} بمبلغ {المبلغ}.\n'
                       'لعرض الفاتورة وحفظها:\n{الرابط}')
    unavailable = 'أُلغيت هذه الفاتورة أو عُدّلت. يرجى التواصل مع المتجر.'

    def __init__(self, invoice):
        super().__init__(invoice, invoice.tenant, invoice.customer)
        self.ref, self.number = str(invoice.pk), invoice.invoice_number
        self.shareable = invoice.status in SaleInvoice.REVENUE_STATUSES

    def context(self):
        return {'invoice': self.obj, 'lines': list(self.obj.lines.select_related('item'))}


class QuoteDocument(SharedDocument):
    title = 'عرض سعر'
    template, styles = 'sales/partials/print_quote.html', 'css/print_quote.css'
    message_key = 'whatsapp_quote_message'
    default_message = ('السلام عليكم {اسم العميل}،\n'
                       'هذا عرض السعر رقم {رقم العرض} من {اسم المتجر} بمبلغ {المبلغ}.\n'
                       'لعرضه وحفظه:\n{الرابط}')
    unavailable = 'لم يعد عرض السعر هذا سارياً. يرجى التواصل مع المتجر.'

    def __init__(self, quote):
        super().__init__(quote, quote.tenant, quote.customer)
        self.ref, self.number = f'q{quote.pk}', quote.quote_number
        self.shareable = quote.status in ('sent', 'accepted', 'converted')

    def context(self):
        return {'quote': self.obj, 'lines': list(self.obj.quote_lines.select_related('item'))}


class StatementDocument(SharedDocument):
    title = 'كشف حساب'
    template, styles = 'sales/partials/shared_statement.html', 'css/reports_base.css'
    message_key = 'whatsapp_statement_message'
    default_message = ('السلام عليكم {اسم العميل}،\n'
                       'نذكّركم بأن الرصيد المستحق عليكم لدى {اسم المتجر} هو {الرصيد}.\n'
                       'لعرض كشف الحساب وحفظه:\n{الرابط}')
    settled_message = ('السلام عليكم {اسم العميل}،\n'
                       'هذا كشف حسابكم لدى {اسم المتجر}، ولا يوجد عليكم رصيد مستحق.\n'
                       'لعرضه وحفظه:\n{الرابط}')
    unavailable = 'كشف الحساب غير متاح. يرجى التواصل مع المتجر.'

    def __init__(self, customer, start, end):
        from .reports import SalesReportGenerator
        self.start, self.end = start, end
        self.report = SalesReportGenerator(customer.tenant, start, end).get_customer_statement(customer.pk)
        super().__init__(customer, customer.tenant, customer)
        self.ref = f's{customer.pk}-{start:%Y%m%d}-{end:%Y%m%d}'
        self.shareable = bool(self.report)

    def amount(self):
        return Decimal(self.report['summary']['closing_balance'].replace(',', ''))

    def message_text(self):
        return super().message_text() if self.amount() > 0 else self.settled_message

    def context(self):
        return {'report': self.report, 'start_date': self.start, 'end_date': self.end, 'print_date': print_date()}

    @property
    def filename(self):
        return f'{self.title} - {self.customer.name} - {self.end:%Y-%m-%d}'


KINDS = (InvoiceDocument, QuoteDocument, StatementDocument)


def load(token):
    """المستند، أو None لرابط غير صحيح. يرفع LinkExpired بعد انتهاء المدة."""
    try:
        value = _signer.unsign(token, max_age=LINK_DAYS * 86400)
    except signing.SignatureExpired as exc:
        raise LinkExpired from exc
    except signing.BadSignature:
        return None
    if value.isdigit():
        invoice = SaleInvoice.objects.select_related('customer', 'tenant', 'agent').filter(pk=value).first()
        return invoice and InvoiceDocument(invoice)
    if re.fullmatch(r'q\d+', value):
        quote = SaleQuote.objects.select_related('customer', 'tenant').filter(pk=value[1:]).first()
        return quote and QuoteDocument(quote)
    match = re.fullmatch(r's(\d+)-(\d{8})-(\d{8})', value)
    if match:
        from apps.customers.models import Customer
        customer = Customer.unscoped.select_related('tenant').filter(pk=match[1]).first()
        start, end = (datetime.strptime(d, '%Y%m%d').date() for d in (match[2], match[3]))
        return customer and StatementDocument(customer, start, end)
    return None


# ── نصوص الرسائل في إعدادات المتجر ───────────────────────────────────────

def message_template(tenant, kind):
    settings_obj, _ = TenantSettings.objects.get_or_create(tenant=tenant)
    return (settings_obj.custom_settings or {}).get(kind.message_key) or kind.default_message


def message_templates(tenant):
    return {kind.message_key: message_template(tenant, kind) for kind in KINDS}


def update_message_templates(settings_obj, data):
    """يحفظ النصوص المرسلة من شاشة الإعدادات. الفارغ أو المطابق للأصل يعود إلى النص الافتراضي."""
    custom = dict(settings_obj.custom_settings or {})
    for kind in KINDS:
        if kind.message_key not in data:
            continue
        text = str(data[kind.message_key] or '').replace('\r\n', '\n').strip()[:MESSAGE_MAX]
        if text and text != kind.default_message:
            custom[kind.message_key] = text
        else:
            custom.pop(kind.message_key, None)
    settings_obj.custom_settings = custom
