"""
repair_ledger_reversals — يصحّح أرصدة العملاء والموردين التي أفسدها العكس المكرر للقيود.

لماذا: قبل الإصلاح كان إلغاء/تعديل فاتورة يعكس كل القيود الأصلية لمرجعها،
بما فيها قيود سبق عكسها في تعديل سابق. فالفاتورة الآجلة التي عُدّلت (أو حُفظت
من شاشة التعديل) ثم أُلغيت تترك رصيد العميل سالباً بقيمتها. وكان إلغاء/تعديل
أمر شراء نقدي/بنكي لا يعكس قيد السداد المرحَّل عند التأكيد.

ما يفعله: لكل فاتورة بيع وأمر شراء يحسب صافي قيود مرجعها لكل (عميل/مورد،
نوع قيد) ويقارنه بالمتوقع من حالة الفاتورة الحالية:
  - ملغاة أو مسودة: الصافي المتوقع صفر.
  - مؤكدة (أو مرتجعة/قيد التسليم): ما يرحّله التأكيد بمبالغ الفاتورة الحالية.
    تُفحص هذه فقط إن كان لمرجعها قيد عكسي واحد على الأقل (أي عُدّلت)، تجنباً
    لمس فواتير لم يمسّها الخطأ.
ويسجّل الفرق قيداً عكسياً على المرجع نفسه (is_reversal=True)، فيبقى كشف الحساب
قابلاً للتتبع ولا يُحذف شيء.

الوضع الافتراضي معاينة فقط (لا يكتب شيئاً). أضف --apply للتنفيذ الفعلي.

    python manage.py repair_ledger_reversals
    python manage.py repair_ledger_reversals --tenant 3
    python manage.py repair_ledger_reversals --tenant 3 --apply
"""
from collections import defaultdict
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.core.models import Tenant
from apps.purchases.models import PurchaseInvoice, SupplierLedger
from apps.sales.models import CustomerLedger, SaleInvoice

ZERO = Decimal('0')
FIX_NOTE = 'تصحيح عكس مكرر لقيود {number}'


def expected_sale_entries(invoice):
    """صافي قيود مرجع sale_invoice المتوقع: {(customer_id, entry_type): amount}."""
    if invoice.status in ('draft', 'cancelled') or not invoice.customer_id:
        return {}
    total = invoice.grand_total or ZERO
    pm = invoice.payment_method
    cid = invoice.customer_id
    if pm in ('cash', 'bank'):
        return {(cid, 'invoice'): total, (cid, 'payment'): -total}
    if pm == 'credit':
        return {(cid, 'invoice'): total}
    if pm == 'mixed':
        cash_amt = invoice.cash_amount or ZERO
        bank_amt = invoice.bank_amount or ZERO
        insurance_amt = getattr(invoice, 'insurance_amount', None) or ZERO
        return {(cid, 'invoice'): total - insurance_amt, (cid, 'payment'): -(cash_amt + bank_amt)}
    return None  # طريقة دفع غير معروفة: لا نخمّن


def expected_purchase_entries(invoice):
    """صافي قيود مراجع أمر الشراء المتوقع: {(reference_type, supplier_id, entry_type): amount}."""
    if invoice.status in ('draft', 'cancelled') or not invoice.supplier_id:
        return {}
    total = invoice.grand_total or ZERO
    pm = invoice.payment_method
    sid = invoice.supplier_id
    expected = {('purchase_invoice', sid, 'invoice'): total}
    if pm == 'cash':
        expected[('purchase_payment_cash', sid, 'payment')] = -total
    elif pm == 'bank':
        expected[('purchase_payment_bank', sid, 'payment')] = -total
    elif pm == 'mixed':
        expected[('purchase_payment_cash', sid, 'payment')] = -(invoice.cash_amount or ZERO)
        expected[('purchase_payment_bank', sid, 'payment')] = -(invoice.bank_amount or ZERO)
    elif pm != 'credit':
        return None
    return expected


class Command(BaseCommand):
    help = 'يصحّح أرصدة العملاء والموردين المتأثرة بالعكس المكرر للقيود (معاينة افتراضياً، --apply للتنفيذ).'

    def add_arguments(self, parser):
        parser.add_argument('--tenant', type=int, help='معرّف المشترك (الكل إن لم يُحدَّد)')
        parser.add_argument('--apply', action='store_true', help='نفّذ التصحيحات فعلاً')

    def handle(self, *args, **opts):
        tenants = Tenant.objects.all().order_by('pk')
        if opts['tenant']:
            tenants = tenants.filter(pk=opts['tenant'])
            if not tenants.exists():
                raise CommandError('لا يوجد مشترك بهذا المعرّف.')
        apply = opts['apply']
        total_fixes = 0
        for tenant in tenants:
            with transaction.atomic():
                fixes = self._sales(tenant, apply) + self._purchases(tenant, apply)
            total_fixes += fixes
        mode = 'تم تسجيل' if apply else 'معاينة فقط —'
        self.stdout.write(self.style.SUCCESS(f'{mode} {total_fixes} قيد تصحيح.'))
        if total_fixes and not apply:
            self.stdout.write('أعد التشغيل مع --apply للتنفيذ.')

    # ── المبيعات ─────────────────────────────────────────
    def _sales(self, tenant, apply):
        rows = (
            CustomerLedger.objects
            .filter(tenant=tenant, reference_type='sale_invoice')
            .values('reference_id', 'customer_id', 'entry_type')
            .annotate(net=Sum('amount'))
        )
        actual = defaultdict(dict)
        for r in rows:
            actual[r['reference_id']][(r['customer_id'], r['entry_type'])] = r['net'] or ZERO
        if not actual:
            return 0
        edited = set(
            CustomerLedger.objects
            .filter(tenant=tenant, reference_type='sale_invoice', is_reversal=True)
            .values_list('reference_id', flat=True)
        )
        invoices = SaleInvoice.objects.filter(tenant=tenant, pk__in=actual.keys()).select_related('customer')
        fixes = 0
        for invoice in invoices:
            if invoice.status not in ('draft', 'cancelled') and invoice.pk not in edited:
                continue
            expected = expected_sale_entries(invoice)
            if expected is None:
                self.stdout.write(self.style.WARNING(
                    f'[{tenant.pk}] فاتورة {invoice.invoice_number}: طريقة دفع غير معروفة — تُركت للمراجعة اليدوية.'))
                continue
            current = actual[invoice.pk]
            for key in sorted(set(current) | set(expected), key=lambda k: (k[0] or 0, k[1])):
                diff = expected.get(key, ZERO) - current.get(key, ZERO)
                if diff == 0:
                    continue
                customer_id, entry_type = key
                fixes += 1
                self.stdout.write(
                    f'[{tenant.pk}] فاتورة بيع {invoice.invoice_number} ({invoice.get_status_display()}) '
                    f'— عميل #{customer_id} نوع {entry_type}: الصافي {current.get(key, ZERO)} '
                    f'والمتوقع {expected.get(key, ZERO)} → تصحيح {diff}'
                )
                if apply:
                    prev = (CustomerLedger.objects.filter(tenant=tenant, customer_id=customer_id)
                            .aggregate(s=Sum('amount'))['s'] or ZERO)
                    CustomerLedger.objects.create(
                        tenant=tenant, customer_id=customer_id, entry_type=entry_type,
                        amount=diff, entry_date=timezone.localdate(),
                        reference_type='sale_invoice', reference_id=invoice.pk,
                        running_balance=prev + diff, is_reversal=True,
                        notes=FIX_NOTE.format(number=invoice.invoice_number),
                    )
        return fixes

    # ── المشتريات ────────────────────────────────────────
    def _purchases(self, tenant, apply):
        ref_types = ('purchase_invoice', 'purchase_payment_cash', 'purchase_payment_bank')
        rows = (
            SupplierLedger.objects
            .filter(tenant=tenant, reference_type__in=ref_types)
            .values('reference_type', 'reference_id', 'supplier_id', 'entry_type')
            .annotate(net=Sum('amount'), hc=Sum('hc_amount'))
        )
        actual = defaultdict(dict)
        has_hc = set()
        for r in rows:
            actual[r['reference_id']][(r['reference_type'], r['supplier_id'], r['entry_type'])] = r['net'] or ZERO
            if r['hc'] is not None:
                has_hc.add(r['reference_id'])
        if not actual:
            return 0
        edited = set(
            SupplierLedger.objects
            .filter(tenant=tenant, reference_type__in=ref_types, is_reversal=True)
            .values_list('reference_id', flat=True)
        )
        invoices = PurchaseInvoice.objects.filter(tenant=tenant, pk__in=actual.keys())
        fixes = 0
        for invoice in invoices:
            # قيد السداد عند التأكيد لم يكن يُعكس أبداً، فالأمر الملغى يُفحص دائماً،
            # والمؤكد يُفحص إن عُدّل (له قيد عكسي).
            if invoice.status not in ('draft', 'cancelled') and invoice.pk not in edited:
                continue
            expected = expected_purchase_entries(invoice)
            if expected is None:
                self.stdout.write(self.style.WARNING(
                    f'[{tenant.pk}] أمر شراء {invoice.invoice_number}: طريقة دفع غير معروفة — تُرك للمراجعة اليدوية.'))
                continue
            current = actual[invoice.pk]
            for key in sorted(set(current) | set(expected), key=lambda k: (k[0], k[1] or 0, k[2])):
                diff = expected.get(key, ZERO) - current.get(key, ZERO)
                if diff == 0:
                    continue
                reference_type, supplier_id, entry_type = key
                fixes += 1
                hc_note = ' (فيه عملة صعبة: راجع رصيد العملة الصعبة يدوياً)' if invoice.pk in has_hc else ''
                self.stdout.write(
                    f'[{tenant.pk}] أمر شراء {invoice.invoice_number} ({invoice.get_status_display()}) '
                    f'— مورد #{supplier_id} {reference_type}/{entry_type}: الصافي {current.get(key, ZERO)} '
                    f'والمتوقع {expected.get(key, ZERO)} → تصحيح {diff}{hc_note}'
                )
                if apply:
                    prev = (SupplierLedger.objects.filter(tenant=tenant, supplier_id=supplier_id)
                            .aggregate(s=Sum('amount'))['s'] or ZERO)
                    SupplierLedger.objects.create(
                        tenant=tenant, supplier_id=supplier_id, entry_type=entry_type,
                        amount=diff, entry_date=timezone.localdate(),
                        reference_type=reference_type, reference_id=invoice.pk,
                        running_balance=prev + diff, is_reversal=True,
                        notes=FIX_NOTE.format(number=invoice.invoice_number),
                    )
        return fixes
