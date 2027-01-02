"""
repair_sale_stock_reversals — يزيل الكميات الوهمية التي أعادها تكرار تعديل فاتورة البيع، ويصحّح «الرصيد بعد».

لماذا: قبل 2027-01-02 كان كل تعديل (أو إلغاء بعد تعديل) يعكس كل حركات البيع السابقة للفاتورة، ومنها ما عُكس من قبل.

ما يفعله، لكل فاتورة ومخزن وصنف: يقارن صافي الحركات ببنود الفاتورة الحالية. والزيادة تُطابَق بأسطر الإرجاع المكررة نفسها
فتُحذف (بعد حفظها كاملة في ملف JSON)، وتُخصم من كمية المخزن، ثم يُعاد حساب «الرصيد بعد» لكل حركات الصنف في المخزن.
ما لا يطابق الخطأ تماماً، أو يجعل الكمية سالبة، لا يُلمس ويُطبع للمراجعة.

الافتراضي معاينة فقط:
    python manage.py repair_sale_stock_reversals [--tenant 7]
    python manage.py repair_sale_stock_reversals --tenant 7 --apply --backup-dir /path
"""
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from django.core import serializers
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.core.models import Tenant
from apps.sales.models import SaleInvoice, SaleInvoiceLine, StockMovement
from apps.stocks.models import StockQuantity

ZERO, UNIT = Decimal('0'), Decimal('0.0001')
SOLD = ('confirmed', 'returned', 'partially_returned')


def signed(mv):
    return mv.quantity if mv.direction == 'in' else -mv.quantity


def phantom_returns(movements):
    """
    أسطر الإرجاع الزائدة من حركات فاتورة لصنف في مخزن (بالترتيب)، أو None إن لم تطابق نمط الخطأ.
    كل دفعة إرجاع متتالية كانت تعيد كل البيع السابق، الأحدث أولاً: فالصحيح ما يساوي الخارج فعلاً، والباقي مكرر.
    """
    extra, batch, out = [], [], ZERO

    def close():
        nonlocal out
        if not batch:
            return True
        for ordered in (batch, batch[::-1]):
            kept, rest = ZERO, []
            for mv in ordered:
                if kept < out:
                    kept += mv.quantity
                else:
                    rest.append(mv)
            if kept == out:
                break
        else:
            return False
        extra.extend(rest)
        out = ZERO
        batch.clear()
        return True

    for mv in movements:
        if mv.direction == 'in':
            if not mv.is_reversal:
                return None
            batch.append(mv)
            continue
        if not close():
            return None
        out += mv.quantity
    return extra if close() else None


class Command(BaseCommand):
    help = 'يزيل الكميات التي أعادها تكرار تعديل فواتير البيع (معاينة ما لم يُمرَّر --apply)'

    def add_arguments(self, parser):
        parser.add_argument('--tenant', type=int)
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--backup-dir', help='مجلد ملف النسخة قبل الحذف (مطلوب مع --apply)')

    def handle(self, *args, **options):
        if options['apply'] and not options['backup_dir']:
            raise CommandError('--apply يحتاج --backup-dir')
        tenants = Tenant.objects.order_by('pk')
        if options['tenant']:
            tenants = tenants.filter(pk=options['tenant'])
        for tenant in tenants:
            with transaction.atomic():
                self.repair(tenant, options)

    def repair(self, tenant, options):
        expected = defaultdict(Decimal)
        for line in SaleInvoiceLine.objects.filter(tenant=tenant, invoice__status__in=SOLD).select_related('invoice', 'item'):
            if line.item.item_type != 'service':
                expected[(line.invoice_id, line.invoice.stock_id, line.item_id)] += (line.quantity * (line.unit_factor or 1)).quantize(UNIT)
        groups = defaultdict(list)
        for mv in StockMovement.objects.filter(tenant=tenant, reference_type='sale_invoice').select_related('item', 'stock').order_by('pk'):
            groups[(mv.reference_id, mv.stock_id, mv.item_id)].append(mv)
        numbers = dict(SaleInvoice.objects.filter(tenant=tenant).values_list('pk', 'invoice_number'))

        delete, review = defaultdict(list), []
        for key, movements in groups.items():
            excess = expected[key] + sum((signed(mv) for mv in movements), ZERO)
            if excess == 0:
                continue
            extra = phantom_returns(movements)
            if extra is None or sum((mv.quantity for mv in extra), ZERO) != excess:
                review.append(f'{numbers.get(key[0], key[0])} · {movements[0].item.name}: فرق {excess:f} لا يطابق الخطأ')
                continue
            delete[key[1:]] += extra

        # التعديل كان يُكتب «إلغاء»: إرجاع تلاه بيع للفاتورة نفسها هو تعديل
        last_sale = {}
        for (invoice_id, _, _), movements in groups.items():
            sales = [mv.pk for mv in movements if mv.direction == 'out']
            last_sale[invoice_id] = max([last_sale.get(invoice_id, 0)] + sales)
        relabel = [mv for movements in groups.values() for mv in movements
                   if mv.is_reversal and mv.pk < last_sale[mv.reference_id] and mv.notes.startswith('إلغاء فاتورة بيع')]

        locked = StockQuantity.objects.select_for_update() if options['apply'] else StockQuantity.objects
        deleted, changed = [], []
        for (stock_id, item_id), extra in sorted(delete.items()):
            sq = locked.select_related('item', 'stock').get(tenant=tenant, stock_id=stock_id, item_id=item_id)
            history = list(StockMovement.objects.filter(tenant=tenant, stock_id=stock_id, item_id=item_id).order_by('pk'))
            amount = sum((mv.quantity for mv in extra), ZERO)
            label = f'{sq.item.name} · {sq.stock.name}'
            if sum((signed(mv) for mv in history), ZERO) != sq.quantity:
                review.append(f'{label}: الكمية لا تساوي مجموع الحركات')
                continue
            if sq.quantity - amount < max(ZERO, sq.reserved_quantity):
                review.append(f'{label}: الخصم {amount:f} أكبر من المتاح {sq.quantity:f}')
                continue
            invoices = '، '.join(sorted({numbers.get(mv.reference_id, str(mv.reference_id)) for mv in extra}))
            self.stdout.write(f'  {label}: {sq.quantity:f} ← {sq.quantity - amount:f}  (زيادة وهمية {amount:f} من {invoices})')
            gone, running = {mv.pk for mv in extra}, ZERO
            deleted += extra
            for mv in history:
                if mv.pk in gone:
                    continue
                running += signed(mv)
                if mv.balance_after != running:
                    changed.append((mv, mv.balance_after, running))
            changed.append((sq, sq.quantity, sq.quantity - amount))

        gone = {mv.pk for mv in deleted}
        relabel = [mv for mv in relabel if mv.pk not in gone]
        self.stdout.write(f'{tenant.pk} {tenant.name}: أصناف {len(delete)}، أسطر مكررة {len(deleted)}، تسمية تعديل {len(relabel)}، للمراجعة {len(review)}')
        for text in review:
            self.stdout.write(f'  ! {text}')
        if not options['apply'] or not (deleted or relabel):
            return

        path = Path(options['backup_dir']) / f'sale-stock-repair-{tenant.pk}-{timezone.now():%Y%m%d-%H%M%S}.json'
        path.write_text(json.dumps({
            'deleted': json.loads(serializers.serialize('json', deleted)),
            'changed': [{'model': row._meta.label, 'pk': row.pk, 'before': str(before), 'after': str(after)} for row, before, after in changed],
            'relabelled': [mv.pk for mv in relabel],
        }, ensure_ascii=False, indent=1), encoding='utf-8')
        for mv in deleted:
            mv.delete()
        for row, _, after in changed:
            field = 'quantity' if isinstance(row, StockQuantity) else 'balance_after'
            setattr(row, field, after)
            row.save(update_fields=[field, 'updated_at'])
        for mv in relabel:
            mv.notes = 'تعديل' + mv.notes[len('إلغاء'):]
            mv.save(update_fields=['notes', 'updated_at'])
        self.stdout.write(f'  حُفظت النسخة في {path}')
