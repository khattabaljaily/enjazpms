"""إرسال المستندات للعميل بواتساب، وصفحة العميل العامة، وحفظها PDF."""
import json
from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.activity_service import log_activity
from apps.accounts.decorators import require_permission
from apps.core import ratelimit
from apps.core.models import current_branch_id
from apps.core.pdf import PdfError, pdf_response
from apps.core.phones import dial_code, international
from apps.core.utils import enforce_branch_ownership, resolve_report_scope
from apps.customers.models import Customer

from . import sharing
from .models import SaleInvoice, SaleQuote

PUBLIC_PDF_LIMIT = 20       # ملف لكل عنوان في الساعة


def _fail(message, status=400):
    return JsonResponse({'success': False, 'message': message}, status=status,
                        json_dumps_params={'ensure_ascii': False})


def _own_invoice(request, pk):
    invoice = get_object_or_404(
        SaleInvoice.objects.select_related('customer', 'tenant', 'agent', 'stock'), pk=pk, tenant=request.tenant)
    enforce_branch_ownership(request, invoice, field='stock__branch')
    return sharing.InvoiceDocument(invoice)


@login_required
@require_permission('view_sales')
@require_GET
def invoice_pdf(request, pk):
    document = _own_invoice(request, pk)
    try:
        return pdf_response(document.pdf(), document.filename)
    except PdfError as exc:
        return _fail(str(exc), 503)


# ── واتساب ────────────────────────────────────────────────────────────────

def _whatsapp(request, document, not_ready):
    """GET: نص الرسالة ورقم العميل. POST: يتحقق من الرقم ويحفظه للعميل إن لم يكن له رقم."""
    if not document.shareable:
        return _fail(not_ready)
    country, customer = document.tenant.country, document.customer
    can_save = bool(customer and not customer.phone.strip() and request.user.has_perm_key('change_customers'))
    if request.method == 'GET':
        stored = customer.phone if customer else ''
        full = international(stored, country)
        return JsonResponse({
            'success': True, 'phone': f'+{full}' if full else stored, 'dial_code': dial_code(country),
            'will_save': can_save, 'message': document.message(document.url(request)),
        }, json_dumps_params={'ensure_ascii': False})

    try:
        phone = str(json.loads(request.body).get('phone') or '').strip()
    except (ValueError, AttributeError):
        return _fail('طلب غير صالح')
    full = international(phone, country)
    if not full:
        return _fail('رقم الهاتف غير صحيح. اكتبه كاملاً، ويمكن أن يبدأ بمفتاح الدولة مثل +249')
    if can_save:
        customer.phone = f'+{full}'
        customer.save(update_fields=['phone', 'updated_at'])
    log_activity(request, f'إرسال {document.title} بواتساب', f'{document.filename} — إلى: +{full}', 'other')
    return JsonResponse({'success': True, 'phone': full, 'saved': can_save})


@login_required
@require_permission('view_sales')
@require_permission('send_invoice_email')
@require_http_methods(['GET', 'POST'])
def invoice_whatsapp(request, pk):
    return _whatsapp(request, _own_invoice(request, pk), 'يمكن إرسال الفاتورة المؤكدة فقط')


@login_required
@require_permission('view_quotes')
@require_permission('send_invoice_email')
@require_http_methods(['GET', 'POST'])
def quote_whatsapp(request, pk):
    quote = get_object_or_404(SaleQuote.objects.select_related('customer', 'tenant', 'stock'), pk=pk, tenant=request.tenant)
    enforce_branch_ownership(request, quote, field='stock__branch')
    return _whatsapp(request, sharing.QuoteDocument(quote), 'يمكن إرسال عرض السعر بعد اعتماده بزر «إرسال»')


@login_required
@require_permission('view_sales_customer_statement_report')
@require_permission('send_invoice_email')
@require_http_methods(['GET', 'POST'])
def statement_whatsapp(request, pk):
    branch, _, _ = resolve_report_scope(request)
    customer = get_object_or_404(Customer.objects.select_related('tenant'), pk=pk, tenant=request.tenant)
    if branch is not None and customer.branch_id != branch.pk:
        return _fail('العميل غير موجود', 404)
    today = timezone.localdate()
    try:
        start = parse_date(request.GET.get('start_date') or '') or today - timedelta(days=30)
        end = parse_date(request.GET.get('end_date') or '') or today
    except ValueError:
        return _fail('التاريخ غير صحيح')
    return _whatsapp(request, sharing.StatementDocument(customer, start, end), 'لا توجد بيانات لهذا العميل')


# ── صفحة العميل (بلا تسجيل دخول) ─────────────────────────────────────────

def _private(response):
    response['X-Robots-Tag'] = 'noindex, nofollow'
    response['Referrer-Policy'] = 'no-referrer'
    response['Cache-Control'] = 'private, no-store'
    return response


def _notice(request, title, text, status):
    return _private(render(request, 'sales/public_document_notice.html', {'title': title, 'text': text}, status=status))


def _public(request, token, respond):
    """يحمّل المستند بلا عزل فرع (الرابط الموقَّع هو الإذن) وبتوقيت المتجر، ثم يستدعي respond(document)."""
    scope = current_branch_id.set(None)
    try:
        try:
            document = sharing.load(token)
        except sharing.LinkExpired:
            return _notice(request, 'انتهت صلاحية الرابط',
                           f'يعمل الرابط {sharing.LINK_DAYS} يوماً. يرجى طلب رابط جديد من المتجر.', 410)
        if not document:
            return _notice(request, 'الرابط غير صحيح', 'يرجى التأكد من الرابط أو طلبه من المتجر مرة أخرى.', 404)
        if not document.shareable:
            return _notice(request, 'المستند غير متاح', document.unavailable, 410)
        with timezone.override(document.tenant.timezone or None):
            return _private(respond(document))
    finally:
        current_branch_id.reset(scope)


@require_GET
def public_document(request, token):
    return _public(request, token, lambda document: render(
        request, 'sales/public_document.html', {**document.render_context(), 'token': token}))


@require_GET
def public_document_pdf(request, token):
    def respond(document):
        if not ratelimit.allow_ip(request, 'public-pdf', PUBLIC_PDF_LIMIT, 3600):
            return _notice(request, 'محاولات كثيرة', 'يرجى المحاولة بعد قليل.', 429)
        try:
            return pdf_response(document.pdf(), document.filename)
        except PdfError as exc:
            return _notice(request, 'تعذر حفظ الملف', str(exc), 503)
    return _public(request, token, respond)
