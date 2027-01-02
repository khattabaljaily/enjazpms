from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.core.locking import lock_status
from apps.sales.models import StockMovement
from apps.stocks.models import StockQuantity
from apps.treasury.services import post_treasury_disbursement, post_treasury_receipt
from apps.bank_accounts.models import BankAccountMovement
from apps.bank_accounts.services import post_bank_account_disbursement, post_bank_account_receipt

from .models import (
    PurchaseInvoice,
    PurchaseInvoiceLine,
    PurchasePayment,
    PurchaseReturn,
    PurchaseReturnLine,
    SupplierLedger,
)


def _is_stock_tracked_item(item):
    return getattr(item, 'item_type', None) != 'service'


def _get_stock_qty(tenant, stock, item):
    return (
        StockQuantity.objects.select_for_update()
        .get(tenant=tenant, stock=stock, item=item)
    )


def _add_stock(tenant, stock, item, qty, unit_cost, invoice):
    if not _is_stock_tracked_item(item):
        return

    sq = _get_stock_qty(tenant, stock, item)
    sq.quantity += qty
    sq.save(update_fields=['quantity', 'updated_at'])

    StockMovement.objects.create(
        tenant=tenant,
        item=item,
        stock=stock,
        movement_type='purchase_in',
        direction='in',
        quantity=qty,
        unit_cost=unit_cost,
        movement_date=invoice.invoice_date,
        reference_type='purchase_invoice',
        reference_id=invoice.id,
        balance_after=sq.quantity,
        notes=f'شراء — أمر شراء {invoice.invoice_number}',
    )

    if unit_cost and unit_cost > 0 and item.cost_price != unit_cost:
        item.cost_price = unit_cost
        update_fields = ['cost_price']
        if getattr(tenant, 'hard_currency_mode', False) and tenant.exchange_rate:
            hc_rate = Decimal(str(tenant.exchange_rate))
            item.cost_price_hc = (unit_cost / hc_rate).quantize(Decimal('0.0001'))
            update_fields.append('cost_price_hc')
        item.save(update_fields=update_fields)


# مراجع حركات المخزون التي يُنشئها أمر الشراء: الإدخال عند التأكيد (وعكسه عند
# الإلغاء) وفروق التعديل بعد التأكيد.
_PURCHASE_STOCK_REFERENCES = ('purchase_invoice', 'purchase_invoice_edit')


def _purchase_stock_net(tenant, invoice):
    """
    صافي الكمية التي أدخلها أمر الشراء فعلاً لكل (مخزن، صنف)، محسوباً من سجل
    حركاته كلها: الإدخال الأصلي + فروق التعديلات + أي عكس سابق.
    يُرجع {(stock_id, item_id): Decimal}.
    """
    net = {}
    movements = StockMovement.objects.filter(
        tenant=tenant,
        reference_type__in=_PURCHASE_STOCK_REFERENCES,
        reference_id=invoice.id,
    ).values('stock_id', 'item_id', 'direction', 'quantity')
    for mv in movements:
        key = (mv['stock_id'], mv['item_id'])
        signed = mv['quantity'] if mv['direction'] == 'in' else -mv['quantity']
        net[key] = net.get(key, Decimal('0')) + signed
    return net


def _fmt_qty(value: Decimal) -> str:
    normalized = value.normalize()
    if normalized == normalized.to_integral():
        return str(normalized.quantize(Decimal('1')))
    text = format(normalized, 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def _adjust_stock_for_purchase_edit(tenant, invoice, old_lines, new_lines):
    """
    يطابق مخزون أمر الشراء مع بنوده الجديدة: الهدف لكل (مخزن، صنف) هو كميات
    البنود الجديدة في مخزن الأمر الحالي، والفرق يُحسب من صافي حركات الأمر
    الفعلية (لا من البنود القديمة). لذلك:
      - تغيير مخزن الأمر يُخرج الكمية من المخزن القديم ويُدخلها للجديد.
      - التعديلات المتتالية لا تتراكم أخطاؤها.
      - التقليل الذي لا يغطيه رصيد المخزن يُرفض بدل خصم جزء منه بصمت.
    """
    from apps.items.models import Item

    target = {}
    items = {}
    for line in list(old_lines) + list(new_lines):
        items[line.item_id] = line.item
    for line in new_lines:
        if not _is_stock_tracked_item(line.item):
            continue
        qty_base = (line.quantity * (line.unit_factor or Decimal('1'))).quantize(Decimal('0.0001'))
        key = (invoice.stock_id, line.item_id)
        target[key] = target.get(key, Decimal('0')) + qty_base

    current = _purchase_stock_net(tenant, invoice)

    for key in sorted(set(current) | set(target)):
        stock_id, item_id = key
        old_qty = current.get(key, Decimal('0'))
        new_qty = target.get(key, Decimal('0'))
        delta = new_qty - old_qty
        if delta == 0:
            continue
        item = items.get(item_id) or Item.objects.get(pk=item_id, tenant=tenant)
        if not _is_stock_tracked_item(item):
            continue

        sq = _get_stock_qty(tenant, stock_id, item)
        if delta > 0:
            adjustment = delta
            sq.quantity += adjustment
            movement_type, direction, action_label = 'adjustment_in', 'in', 'زيادة'
        else:
            adjustment = -delta
            if sq.quantity < adjustment:
                raise ValueError(
                    f"لا يمكن تعديل أمر الشراء: كمية «{item.name}» الحالية في المخزن "
                    f"({_fmt_qty(sq.quantity)}) أقل من الكمية المراد خصمها ({_fmt_qty(adjustment)})."
                )
            sq.quantity -= adjustment
            movement_type, direction, action_label = 'adjustment_out', 'out', 'تقليل'

        sq.save(update_fields=['quantity', 'updated_at'])
        note_text = (
            f"تعديل أمر شراء بعد التحرير — {action_label} الكمية "
            f"من {_fmt_qty(old_qty)} إلى {_fmt_qty(new_qty)}"
            f" ({invoice.invoice_number})"
        )
        StockMovement.objects.create(
            tenant=tenant,
            item=item,
            stock_id=stock_id,
            movement_type=movement_type,
            direction=direction,
            quantity=adjustment,
            unit_cost=Decimal('0'),
            movement_date=timezone.localdate(),
            balance_after=sq.quantity,
            reference_type='purchase_invoice_edit',
            reference_id=invoice.id,
            notes=note_text,
            is_reversal=False,
        )


def _reverse_stock_movements(tenant, invoice):
    """
    يُخرج من المخزون صافي ما أدخله أمر الشراء فعلاً لكل (مخزن، صنف): الإدخال
    الأصلي مع فروق التعديلات. قبل هذا كان يعكس حركة الإدخال الأصلية فقط، فإلغاء
    أمر زِيدت كميته يترك الزيادة في المخزن، وإلغاء أمر قُلّلت كميته يخصم أكثر
    مما بقي منه (أو يُرفض).
    """
    from apps.items.models import Item

    net = _purchase_stock_net(tenant, invoice)
    for (stock_id, item_id), qty in sorted(net.items()):
        if qty <= 0:
            continue
        item = Item.objects.get(pk=item_id, tenant=tenant)
        if not _is_stock_tracked_item(item):
            continue

        sq = _get_stock_qty(tenant, stock_id, item)
        if sq.quantity < qty:
            raise ValueError(
                f"لا يمكن إلغاء أمر الشراء: كمية «{item.name}» الحالية أقل من الكمية المراد عكسها."
            )
        original = (
            StockMovement.objects
            .filter(tenant=tenant, reference_type='purchase_invoice', reference_id=invoice.id,
                    movement_type='purchase_in', stock_id=stock_id, item_id=item_id)
            .order_by('-id').first()
        )
        sq.quantity -= qty
        sq.save(update_fields=['quantity', 'updated_at'])
        StockMovement.objects.create(
            tenant=tenant,
            item=item,
            stock_id=stock_id,
            movement_type='adjustment_out',
            direction='out',
            quantity=qty,
            unit_cost=original.unit_cost if original else Decimal('0'),
            balance_after=sq.quantity,
            reference_type='purchase_invoice',
            reference_id=invoice.id,
            movement_date=timezone.localdate(),
            notes=f'إلغاء أمر شراء: {original.notes}' if original and original.notes else 'إلغاء أمر شراء',
            is_reversal=True,
        )


def _invoice_cash_treasury(tenant, invoice):
    """
    الخزينة النقدية لفاتورة الشراء: فاتورة المخزن المركزي تُسدَّد نقداً من خزينة
    الإدارة المركزية (بالعملة المحلية). غير ذلك: None، فتُختار خزينة المستخدم
    الافتراضية كالمعتاد (خزينة فرعه).
    """
    stock = getattr(invoice, 'stock', None)
    if stock is None or not stock.is_central:
        return None
    from apps.treasury.models import Treasury
    treasury = Treasury.objects.filter(
        tenant=tenant, is_head_office=True, is_hard_currency=False, is_active=True,
    ).order_by('id').first()
    if treasury is None:
        raise ValueError('لا توجد خزينة للإدارة المركزية لتسجيل الدفع النقدي.')
    return treasury


def _apply_payment(tenant, invoice, method, amount, date, reference='', notes='', bank_account=None):
    amount = Decimal(str(amount or 0))
    if amount <= 0:
        return None

    payment = PurchasePayment.objects.create(
        tenant=tenant,
        invoice=invoice,
        payment_method=method,
        amount=amount,
        payment_date=date,
        reference_number=reference,
        notes=notes,
    )

    if method == 'cash':
        post_treasury_disbursement(
            tenant=tenant,
            amount=amount,
            date=date,
            reference_type='purchase_payment',
            reference_id=payment.id,
            description=notes or f'دفعة أمر شراء {invoice.invoice_number}',
            user=getattr(invoice, 'updated_by', None) or getattr(invoice, 'created_by', None),
            treasury=_invoice_cash_treasury(tenant, invoice),
        )
    elif method == 'bank':
        post_bank_account_disbursement(
            tenant=tenant,
            amount=amount,
            date=date,
            reference_type='purchase_payment',
            reference_id=payment.id,
            description=notes or f'دفعة أمر شراء {invoice.invoice_number}',
            user=getattr(invoice, 'updated_by', None) or getattr(invoice, 'created_by', None),
            bank_account=bank_account,
        )

    return payment


def _reverse_payments(tenant, invoice):
    payments = list(invoice.payments.filter(is_reversed=False))
    for payment in payments:
        if payment.payment_method == 'cash' and payment.amount > 0:
            # تُعاد النقدية إلى الخزينة التي دُفع منها فعلاً (الإدارة المركزية للفاتورة المركزية).
            from apps.treasury.models import TreasuryMovement
            original = TreasuryMovement.objects.filter(
                tenant=tenant, reference_type='purchase_payment', reference_id=payment.id,
                movement_type='disbursement',
            ).select_related('treasury').order_by('id').first()
            post_treasury_receipt(
                tenant=tenant,
                amount=payment.amount,
                date=timezone.localdate(),
                reference_type='purchase_payment',
                reference_id=payment.id,
                description=f'عكس دفعة أمر شراء {invoice.invoice_number}',
                treasury=original.treasury if original else None,
            )
        elif payment.payment_method == 'bank' and payment.amount > 0:
            original_movement = BankAccountMovement.objects.filter(
                tenant=tenant, reference_type='purchase_payment', reference_id=payment.id,
            ).first()
            movement_bank_account = original_movement.bank_account if original_movement else invoice.bank_account
            if movement_bank_account:
                post_bank_account_receipt(
                    tenant=tenant,
                    amount=payment.amount,
                    date=timezone.localdate(),
                    reference_type='purchase_payment',
                    reference_id=payment.id,
                    description=f'عكس دفعة أمر شراء {invoice.invoice_number}',
                    bank_account=movement_bank_account,
                )

        payment.is_reversed = True
        payment.save(update_fields=['is_reversed', 'updated_at'])


def supplier_statement_rows(entries, opening, is_hc=False):
    """
    صفوف كشف المورد من قيود مرتبة (entry_date, id) برصيد جارٍ يبدأ من opening.

    المستند المعدَّل أو الملغى (له قيد عكسي) يُختصر إلى صافيه في صف واحد لكل نوع قيد، وصافي الصفر لا يظهر.
    الرصيد يُجمع من الصفوف نفسها لا من running_balance المخزَّن، فلا يبقى فيه أثر فاتورة أُلغيت.
    مع is_hc تُجمع hc_amount؛ والقيد الذي بلا قيمة بالعملة الصعبة يظهر برصيد None ولا يدخل في المجموع.
    يعيد: [(آخر قيد، الصافي المحلي، صافي العملة أو None، الرصيد أو None، معدَّل؟)]، والرصيد الختامي.
    """
    reversed_docs = {(e.reference_type, e.reference_id) for e in entries
                     if e.is_reversal and e.reference_type and e.reference_id}
    groups = {}
    for e in entries:
        doc = (e.reference_type, e.reference_id)
        groups.setdefault(doc + (e.entry_type,) if doc in reversed_docs else e.id, []).append(e)

    rows, balance = [], opening
    for group in sorted(groups.values(), key=lambda g: (g[-1].entry_date, g[-1].id)):
        last = group[-1]
        edited = (last.reference_type, last.reference_id) in reversed_docs
        net = sum((e.amount for e in group), Decimal('0'))
        hc_values = [e.hc_amount for e in group if e.hc_amount is not None]
        hc_net = sum(hc_values, Decimal('0')) if hc_values else None
        moved = hc_net if is_hc else net
        if edited and not net and not moved:
            continue
        balance += moved or Decimal('0')
        rows.append((last, net, hc_net, None if moved is None else balance, edited))
    return rows, balance


def _apply_supplier_ledger(tenant, supplier, amount, entry_type, reference_type, reference_id, date, notes='',
                           hc_amount=None, hc_currency='', hc_exchange_rate=None):
    if not supplier:
        return None

    from django.db.models import Sum

    prev = (
        SupplierLedger.objects.filter(tenant=tenant, supplier=supplier)
        .aggregate(s=Sum('amount'))['s']
        or Decimal('0')
    )

    hc_run = None
    if hc_amount is not None:
        hc_prev = (
            SupplierLedger.objects
            .filter(tenant=tenant, supplier=supplier, hc_amount__isnull=False)
            .aggregate(s=Sum('hc_amount'))['s'] or Decimal('0')
        )
        if supplier and getattr(supplier, 'currency', ''):
            hc_prev += (supplier.opening_balance or Decimal('0'))
        hc_run = hc_prev + hc_amount

    return SupplierLedger.objects.create(
        tenant=tenant,
        supplier=supplier,
        entry_type=entry_type,
        amount=amount,
        entry_date=date,
        reference_type=reference_type,
        reference_id=reference_id,
        running_balance=prev + amount,
        notes=notes,
        hc_amount=hc_amount,
        hc_currency=hc_currency or '',
        hc_exchange_rate=hc_exchange_rate,
        hc_running_balance=hc_run,
    )


def _reverse_supplier_ledger(tenant, reference_type, reference_id):
    """
    يُرجع صافي قيود هذا المرجع في SupplierLedger إلى صفر بقيود عكسية (بدلاً من الحذف).

    يُحسب الصافي من كل قيود المرجع — الأصلية والعكسية السابقة معاً — لكل
    (مورد، نوع قيد)، بالعملة المحلية والعملة الصعبة، ثم يُسجَّل قيد عكسي بسالب
    الصافي فقط. لذلك لا يُعكس قيد سبق عكسه مرة ثانية (تعديل أمر شراء مؤكد ثم
    إلغاؤه كان يعكس القيد الأصلي مرتين).
    """
    from django.db.models import Sum as _Sum
    ref_entries = SupplierLedger.objects.filter(
        tenant=tenant,
        reference_type=reference_type,
        reference_id=reference_id,
    )
    groups = (
        ref_entries
        .values('supplier_id', 'entry_type')
        .annotate(net=_Sum('amount'), hc_net=_Sum('hc_amount'))
        .order_by('supplier_id', 'entry_type')
    )
    for group in groups:
        net = group['net'] or Decimal('0')
        hc_net = group['hc_net']
        if net == 0 and not hc_net:
            continue
        source = (
            ref_entries
            .filter(supplier_id=group['supplier_id'], entry_type=group['entry_type'], is_reversal=False)
            .order_by('-id')
            .first()
        )
        prev = (
            SupplierLedger.objects
            .filter(tenant=tenant, supplier_id=group['supplier_id'])
            .aggregate(s=_Sum('amount'))['s'] or Decimal('0')
        )
        reversed_amount = -net

        reversed_hc_amount = None
        hc_run = None
        if hc_net is not None:
            reversed_hc_amount = -hc_net
            hc_prev = (
                SupplierLedger.objects
                .filter(tenant=tenant, supplier_id=group['supplier_id'], hc_amount__isnull=False)
                .aggregate(s=_Sum('hc_amount'))['s'] or Decimal('0')
            )
            hc_run = hc_prev + reversed_hc_amount

        source_notes = source.notes if source else ''
        SupplierLedger.objects.create(
            tenant=tenant,
            supplier_id=group['supplier_id'],
            entry_type=group['entry_type'],
            amount=reversed_amount,
            entry_date=timezone.localdate(),
            reference_type=reference_type,
            reference_id=reference_id,
            running_balance=prev + reversed_amount,
            notes=f'إلغاء: {source_notes}' if source_notes else 'إلغاء قيد',
            is_reversal=True,
            hc_amount=reversed_hc_amount,
            hc_currency=(source.hc_currency if source else '') or '',
            hc_exchange_rate=source.hc_exchange_rate if source else None,
            hc_running_balance=hc_run,
        )


def _reverse_purchase_invoice_ledger(tenant, invoice):
    """
    يعكس كل قيود المورد التي يرحّلها تأكيد أمر الشراء: قيد الأمر نفسه وقيود
    السداد النقدي/البنكي عند التأكيد (المرجع فيها هو رقم الأمر). قبل هذا كان
    الإلغاء والتعديل يعكسان قيد الأمر فقط، فيبقى قيد السداد ويظهر رصيد المورد خاطئاً.
    """
    for reference_type in ('purchase_invoice', 'purchase_payment_cash', 'purchase_payment_bank'):
        _reverse_supplier_ledger(tenant, reference_type, invoice.id)


def _deduct_stock(tenant, stock, item, qty, unit_cost, reference_type, reference_id, movement_date, notes=''):
    if not _is_stock_tracked_item(item):
        return

    sq = _get_stock_qty(tenant, stock, item)
    if sq.quantity < qty:
        raise ValueError(
            f"لا يمكن خصم المرتجع: الكمية الحالية لـ «{item.name}» هي {sq.quantity} والمطلوب {qty}."
        )

    sq.quantity -= qty
    sq.save(update_fields=['quantity', 'updated_at'])

    StockMovement.objects.create(
        tenant=tenant,
        item=item,
        stock=stock,
        movement_type='purchase_return_out',
        direction='out',
        quantity=qty,
        unit_cost=unit_cost,
        movement_date=movement_date,
        reference_type=reference_type,
        reference_id=reference_id,
        balance_after=sq.quantity,
        notes=notes,
    )


@transaction.atomic
def confirm_purchase_invoice(invoice: PurchaseInvoice, user, reapply_stock=True) -> PurchaseInvoice:
    lock_status(invoice)
    if invoice.status != 'draft':
        raise ValueError(f"لا يمكن تأكيد أمر شراء بحالة «{invoice.get_status_display()}»." )

    tenant = invoice.tenant
    lines = list(invoice.lines.select_related('item'))
    if not lines:
        raise ValueError('لا يمكن تأكيد أمر شراء فارغ.')

    # الحرس نفسه الذي تمر به شاشة أمر الشراء، هنا في الخدمة (المراجع الثاني B5: مسار تحويل عرض السعر كان يتجاوزه)
    from .input_rules import validate_purchase_input
    validate_purchase_input(
        [{'quantity': Decimal(str(ln.quantity)), 'unit_cost': Decimal(str(ln.unit_cost or 0)),
          'tax_rate': Decimal(str(ln.tax_rate or 0)), 'unit_factor': Decimal(str(ln.unit_factor or 1)),
          'name': ln.item.name} for ln in lines],
        invoice.payment_method, Decimal(str(invoice.cash_amount or 0)), Decimal(str(invoice.bank_amount or 0)))

    if reapply_stock:
        from apps.items.models import ItemBatch
        for line in lines:
            qty_base = (line.quantity * (line.unit_factor or Decimal('1'))).quantize(Decimal('0.0001'))
            _add_stock(
                tenant=tenant,
                stock=invoice.stock,
                item=line.item,
                qty=qty_base,
                unit_cost=line.unit_cost,
                invoice=invoice,
            )
            if line.batch_number or line.expiry_date:
                ItemBatch.objects.create(
                    tenant=tenant,
                    item=line.item,
                    stock=invoice.stock,
                    batch_number=line.batch_number or '',
                    expiry_date=line.expiry_date,
                    quantity_received=qty_base,
                    quantity_remaining=qty_base,
                    purchase_date=invoice.invoice_date,
                )

    total = invoice.grand_total
    pm = invoice.payment_method
    bank_reference = (invoice.bank_reference or '').strip()

    if pm not in {'cash', 'bank', 'credit', 'mixed'}:
        raise ValueError('طريقة الدفع غير مدعومة.')

    if pm == 'credit':
        if not invoice.supplier:
            raise ValueError('أمر الشراء الآجل يتطلب اختيار مورد.')

    # ── فحص الحد الائتماني للمورد ──────────────────────────────
    if invoice.supplier and pm in ('credit', 'mixed'):
        from django.db.models import Sum as _CLSum
        # قفل صف المورد لمنع تجاوز الحد الائتماني عبر Race Condition بين
        # أمري شراء آجلين لنفس المورد يُؤكَّدان في نفس اللحظة.
        from apps.suppliers.models import Supplier
        supplier = Supplier.objects.select_for_update().get(pk=invoice.supplier_id)
        credit_limit = supplier.credit_limit or Decimal('0')
        if credit_limit > 0:
            current_balance = (
                SupplierLedger.objects
                .filter(tenant=tenant, supplier=supplier)
                .aggregate(s=_CLSum('amount'))['s'] or Decimal('0')
            ) + (supplier.opening_balance or Decimal('0'))

            if pm == 'credit':
                credit_amount = total
            else:
                cash_amt = invoice.cash_amount or Decimal('0')
                bank_amt = invoice.bank_amount or Decimal('0')
                credit_amount = max(total - cash_amt - bank_amt, Decimal('0'))

            if credit_amount > 0 and (current_balance + credit_amount) > credit_limit:
                available = max(credit_limit - current_balance, Decimal('0'))
                raise ValueError(
                    f'تجاوز الحد الائتماني للمورد «{supplier.name}». '
                    f'الحد: {credit_limit:,.2f} | '
                    f'المديونية الحالية: {current_balance:,.2f} | '
                    f'المتاح: {available:,.2f}'
                )

    # ── HC helpers ───────────────────────────────────────────
    hc_mode = getattr(tenant, 'hard_currency_mode', False)
    hc_cur  = (tenant.hard_currency or '') if hc_mode else ''
    hc_rate = Decimal(str(tenant.exchange_rate or 1)) if hc_mode and tenant.exchange_rate else None

    def _hc(local_amount):
        if not hc_mode or not hc_rate or hc_rate == 0:
            return None, None, None
        return (local_amount / hc_rate).quantize(Decimal('0.01')), hc_cur, hc_rate

    if pm == 'credit':
        hc_amt, hc_c, hc_r = _hc(total)
        _apply_supplier_ledger(
            tenant=tenant, supplier=invoice.supplier, amount=total,
            entry_type='invoice', reference_type='purchase_invoice',
            reference_id=invoice.id, date=invoice.invoice_date,
            notes=f'أمر شراء {invoice.invoice_number}',
            hc_amount=hc_amt, hc_currency=hc_c, hc_exchange_rate=hc_r,
        )
    elif pm == 'cash':
        _apply_payment(tenant, invoice, 'cash', total, invoice.invoice_date)
        if invoice.supplier:
            hc_amt, hc_c, hc_r = _hc(total)
            _apply_supplier_ledger(
                tenant=tenant, supplier=invoice.supplier, amount=total,
                entry_type='invoice', reference_type='purchase_invoice',
                reference_id=invoice.id, date=invoice.invoice_date,
                notes=f'أمر شراء {invoice.invoice_number}',
                hc_amount=hc_amt, hc_currency=hc_c, hc_exchange_rate=hc_r,
            )
            _apply_supplier_ledger(
                tenant=tenant, supplier=invoice.supplier, amount=-total,
                entry_type='payment', reference_type='purchase_payment_cash',
                reference_id=invoice.id, date=invoice.invoice_date,
                notes=f'سداد نقدي — {invoice.invoice_number}',
                hc_amount=(-hc_amt) if hc_amt is not None else None,
                hc_currency=hc_c, hc_exchange_rate=hc_r,
            )
    elif pm == 'bank':
        if not bank_reference:
            raise ValueError('يرجى إدخال مرجع التحويل البنكي.')
        if not invoice.bank_account:
            raise ValueError('يرجى اختيار الحساب البنكي.')
        _apply_payment(tenant, invoice, 'bank', total, invoice.invoice_date, reference=bank_reference, bank_account=invoice.bank_account)
        if invoice.supplier:
            hc_amt, hc_c, hc_r = _hc(total)
            _apply_supplier_ledger(
                tenant=tenant, supplier=invoice.supplier, amount=total,
                entry_type='invoice', reference_type='purchase_invoice',
                reference_id=invoice.id, date=invoice.invoice_date,
                notes=f'أمر شراء {invoice.invoice_number}',
                hc_amount=hc_amt, hc_currency=hc_c, hc_exchange_rate=hc_r,
            )
            _apply_supplier_ledger(
                tenant=tenant, supplier=invoice.supplier, amount=-total,
                entry_type='payment', reference_type='purchase_payment_bank',
                reference_id=invoice.id, date=invoice.invoice_date,
                notes=f'سداد بنكي — {invoice.invoice_number} ({bank_reference})',
                hc_amount=(-hc_amt) if hc_amt is not None else None,
                hc_currency=hc_c, hc_exchange_rate=hc_r,
            )
    elif pm == 'mixed':
        cash_amt = invoice.cash_amount or Decimal('0')
        bank_amt = invoice.bank_amount or Decimal('0')
        if cash_amt < 0 or bank_amt < 0:
            raise ValueError('مبالغ الدفع المختلط لا يمكن أن تكون سالبة.')

        paid_part = cash_amt + bank_amt
        if paid_part > (total + Decimal('0.005')):
            raise ValueError('مجموع النقدي والبنكي لا يمكن أن يتجاوز إجمالي أمر الشراء.')

        credit_amt = total - paid_part
        if credit_amt < Decimal('0'):
            credit_amt = Decimal('0')

        if credit_amt > Decimal('0.005') and not invoice.supplier:
            raise ValueError('الجزء الآجل في الدفع المختلط يتطلب اختيار مورد.')
        if bank_amt > 0 and not bank_reference:
            raise ValueError('يرجى إدخال مرجع التحويل البنكي للجزء البنكي.')
        if bank_amt > 0 and not invoice.bank_account:
            raise ValueError('يرجى اختيار الحساب البنكي للجزء البنكي.')

        if cash_amt > 0:
            _apply_payment(tenant, invoice, 'cash', cash_amt, invoice.invoice_date)
        if bank_amt > 0:
            _apply_payment(tenant, invoice, 'bank', bank_amt, invoice.invoice_date, reference=bank_reference, bank_account=invoice.bank_account)

        if invoice.supplier:
            hc_total_amt, hc_c, hc_r = _hc(total)
            _apply_supplier_ledger(
                tenant=tenant, supplier=invoice.supplier, amount=total,
                entry_type='invoice', reference_type='purchase_invoice',
                reference_id=invoice.id, date=invoice.invoice_date,
                notes=f'أمر شراء {invoice.invoice_number}',
                hc_amount=hc_total_amt, hc_currency=hc_c, hc_exchange_rate=hc_r,
            )
            if cash_amt > 0:
                hc_c_amt, _, _ = _hc(cash_amt)
                _apply_supplier_ledger(
                    tenant=tenant, supplier=invoice.supplier, amount=-cash_amt,
                    entry_type='payment', reference_type='purchase_payment_cash',
                    reference_id=invoice.id, date=invoice.invoice_date,
                    notes=f'سداد نقدي — {invoice.invoice_number}',
                    hc_amount=(-hc_c_amt) if hc_c_amt is not None else None,
                    hc_currency=hc_c, hc_exchange_rate=hc_r,
                )
            if bank_amt > 0:
                hc_b_amt, _, _ = _hc(bank_amt)
                _apply_supplier_ledger(
                    tenant=tenant, supplier=invoice.supplier, amount=-bank_amt,
                    entry_type='payment', reference_type='purchase_payment_bank',
                    reference_id=invoice.id, date=invoice.invoice_date,
                    notes=f'سداد بنكي — {invoice.invoice_number} ({bank_reference})',
                    hc_amount=(-hc_b_amt) if hc_b_amt is not None else None,
                    hc_currency=hc_c, hc_exchange_rate=hc_r,
                )

    invoice.status = 'confirmed'
    try:
        invoice.confirmed_by = user
        invoice.save(update_fields=['status', 'confirmed_by', 'updated_at'])
    except Exception:
        invoice.save(update_fields=['status', 'updated_at'])
    return invoice


@transaction.atomic
def cancel_purchase_invoice(invoice: PurchaseInvoice, user, reason='') -> PurchaseInvoice:
    lock_status(invoice)
    if invoice.status != 'confirmed':
        raise ValueError('يمكن إلغاء أوامر الشراء المؤكدة فقط. لا يمكن إلغاء أمر عليه مرتجعات.')

    tenant = invoice.tenant
    _reverse_stock_movements(tenant, invoice)
    _reverse_payments(tenant, invoice)
    _reverse_purchase_invoice_ledger(tenant, invoice)

    invoice.status = 'cancelled'
    invoice.cancellation_reason = reason
    invoice.cancelled_at = timezone.now()
    try:
        invoice.cancelled_by = user
        invoice.save(update_fields=['status', 'cancellation_reason', 'cancelled_at', 'cancelled_by', 'updated_at'])
    except Exception:
        invoice.save(update_fields=['status', 'updated_at'])
    return invoice


@transaction.atomic
def confirm_purchase_return(purchase_return: PurchaseReturn, user) -> PurchaseReturn:
    lock_status(purchase_return)
    if purchase_return.status != 'draft':
        raise ValueError(f"لا يمكن تأكيد مرتجع بحالة «{purchase_return.get_status_display()}».")

    invoice = purchase_return.original_invoice
    if invoice.status not in ('confirmed', 'partially_returned'):
        raise ValueError('يمكن إرجاع أوامر الشراء المؤكدة فقط.')
    # KT-47: an unknown refund method must not confirm a return without any settlement
    if purchase_return.refund_method not in dict(PurchaseReturn.REFUND_CHOICES):
        raise ValueError('طريقة التسوية غير صحيحة.')

    tenant = purchase_return.tenant
    lines = list(purchase_return.lines.select_related('invoice_line', 'item'))
    if not lines:
        raise ValueError('لا يمكن تأكيد مرتجع فارغ.')

    total = Decimal('0')
    for rl in lines:
        inv_line = PurchaseInvoiceLine.objects.select_for_update().get(pk=rl.invoice_line_id)
        if rl.returned_quantity > inv_line.returnable_quantity:
            raise ValueError(
                f"الكمية القابلة للإرجاع لـ «{rl.item.name}» هي {inv_line.returnable_quantity} والمطلوب {rl.returned_quantity}."
            )

        _deduct_stock(
            tenant=tenant,
            stock=invoice.stock,
            item=rl.item,
            qty=rl.returned_quantity,
            unit_cost=inv_line.unit_cost,
            reference_type='purchase_return',
            reference_id=purchase_return.id,
            movement_date=purchase_return.return_date,
            notes=f'مرتجع شراء {purchase_return.return_number} — أمر شراء {invoice.invoice_number}',
        )

        inv_line.returned_quantity += rl.returned_quantity
        inv_line.save(update_fields=['returned_quantity', 'updated_at'])

        rl.line_total = (rl.returned_quantity * rl.unit_cost).quantize(Decimal('0.01'))
        rl.save(update_fields=['line_total', 'updated_at'])
        total += rl.line_total

    purchase_return.total_returned = total
    purchase_return.save(update_fields=['total_returned', 'updated_at'])

    if purchase_return.refund_method == 'cash':
        post_treasury_receipt(
            tenant=tenant,
            amount=total,
            date=purchase_return.return_date,
            reference_type='purchase_return',
            reference_id=purchase_return.id,
            description=f'استلام مرتجع شراء {purchase_return.return_number}',
            user=user,
            treasury=_invoice_cash_treasury(tenant, invoice),
        )
    elif purchase_return.refund_method == 'bank':
        if not invoice.bank_account:
            raise ValueError('استرداد المرتجع بنكياً يتطلب أن يكون لأمر الشراء حساب بنكي محدد.')
        post_bank_account_receipt(
            tenant=tenant,
            amount=total,
            date=purchase_return.return_date,
            reference_type='purchase_return',
            reference_id=purchase_return.id,
            description=f'استلام مرتجع شراء {purchase_return.return_number}',
            user=user,
            bank_account=invoice.bank_account,
        )

    if invoice.supplier:
        sup_currency = (invoice.supplier.currency or '').strip()
        _hc_mode = getattr(tenant, 'hard_currency_mode', False)
        _is_hc_sup = _hc_mode and bool(sup_currency)
        ret_hc_amt = ret_hc_cur = ret_hc_rate = None
        if _is_hc_sup:
            try:
                _rate = Decimal(str(tenant.exchange_rate or 1))
                if _rate > 0:
                    ret_hc_amt = -(total / _rate).quantize(Decimal('0.01'))
                    ret_hc_cur = sup_currency
                    ret_hc_rate = _rate
            except Exception:
                pass
        elif _hc_mode:
            try:
                _rate = Decimal(str(tenant.exchange_rate or 1))
                if _rate > 0:
                    ret_hc_amt = -(total / _rate).quantize(Decimal('0.01'))
                    ret_hc_cur = tenant.hard_currency or ''
                    ret_hc_rate = _rate
            except Exception:
                pass
        _apply_supplier_ledger(
            tenant=tenant,
            supplier=invoice.supplier,
            amount=-total,
            entry_type='return',
            reference_type='purchase_return',
            reference_id=purchase_return.id,
            date=purchase_return.return_date,
            notes=f'مرتجع شراء {purchase_return.return_number}',
            hc_amount=ret_hc_amt,
            hc_currency=ret_hc_cur or '',
            hc_exchange_rate=ret_hc_rate,
        )

    all_lines = invoice.lines.all()
    all_returned = all((l.returned_quantity or Decimal('0')) >= (l.quantity or Decimal('0')) for l in all_lines)
    invoice.status = 'returned' if all_returned else 'partially_returned'
    invoice.save(update_fields=['status', 'updated_at'])

    purchase_return.status = 'confirmed'
    try:
        purchase_return.confirmed_by = user
        purchase_return.save(update_fields=['status', 'confirmed_by', 'updated_at'])
    except Exception:
        purchase_return.save(update_fields=['status', 'updated_at'])
    return purchase_return


@transaction.atomic
def cancel_purchase_return(purchase_return: PurchaseReturn, user) -> PurchaseReturn:
    lock_status(purchase_return)
    if purchase_return.status != 'confirmed':
        raise ValueError('يمكن إلغاء المرتجع المؤكد فقط.')

    tenant = purchase_return.tenant
    invoice = purchase_return.original_invoice

    movements = StockMovement.objects.filter(
        tenant=tenant,
        reference_type='purchase_return',
        reference_id=purchase_return.id,
        movement_type='purchase_return_out',
        is_reversal=False,
    ).select_related('item', 'stock')

    for mv in movements:
        if not _is_stock_tracked_item(mv.item):
            continue
        sq = _get_stock_qty(tenant, mv.stock, mv.item)
        sq.quantity += mv.quantity
        sq.save(update_fields=['quantity', 'updated_at'])
        StockMovement.objects.create(
            tenant=tenant,
            item=mv.item,
            stock=mv.stock,
            movement_type='adjustment_in',
            direction='in',
            quantity=mv.quantity,
            unit_cost=mv.unit_cost,
            balance_after=sq.quantity,
            reference_type=mv.reference_type,
            reference_id=mv.reference_id,
            movement_date=timezone.localdate(),
            notes=f'إلغاء مرتجع شراء: {mv.notes}' if mv.notes else 'إلغاء مرتجع شراء',
            is_reversal=True,
        )

    for rl in purchase_return.lines.select_related('invoice_line'):
        inv_line = PurchaseInvoiceLine.objects.select_for_update().get(pk=rl.invoice_line_id)
        inv_line.returned_quantity -= rl.returned_quantity
        if inv_line.returned_quantity < 0:
            inv_line.returned_quantity = Decimal('0')
        inv_line.save(update_fields=['returned_quantity', 'updated_at'])

    if purchase_return.refund_method == 'cash' and purchase_return.total_returned > 0:
        from apps.treasury.models import TreasuryMovement
        original = TreasuryMovement.objects.filter(
            tenant=tenant, reference_type='purchase_return', reference_id=purchase_return.id,
            movement_type='receipt',
        ).select_related('treasury').order_by('id').first()
        post_treasury_disbursement(
            tenant=tenant,
            amount=purchase_return.total_returned,
            date=timezone.localdate(),
            reference_type='purchase_return',
            reference_id=purchase_return.id,
            description=f'عكس استلام مرتجع شراء {purchase_return.return_number}',
            user=user,
            treasury=original.treasury if original else None,
        )
    elif purchase_return.refund_method == 'bank' and purchase_return.total_returned > 0:
        original_movement = BankAccountMovement.objects.filter(
            tenant=tenant, reference_type='purchase_return', reference_id=purchase_return.id,
        ).first()
        movement_bank_account = original_movement.bank_account if original_movement else invoice.bank_account
        if movement_bank_account:
            post_bank_account_disbursement(
                tenant=tenant,
                amount=purchase_return.total_returned,
                date=timezone.localdate(),
                reference_type='purchase_return',
                reference_id=purchase_return.id,
                description=f'عكس استلام مرتجع شراء {purchase_return.return_number}',
                user=user,
                bank_account=movement_bank_account,
            )

    _reverse_supplier_ledger(tenant, 'purchase_return', purchase_return.id)

    if invoice.status in ('returned', 'partially_returned'):
        invoice.status = 'confirmed'
        invoice.save(update_fields=['status', 'updated_at'])

    purchase_return.status = 'cancelled'
    purchase_return.save(update_fields=['status', 'updated_at'])
    return purchase_return


@transaction.atomic
def edit_confirmed_purchase_invoice(invoice: PurchaseInvoice, header_data: dict, lines_data: list, user) -> PurchaseInvoice:
    lock_status(invoice)
    if invoice.status != 'confirmed':
        raise ValueError('تعديل هذا الأمر مسموح للحالة المؤكدة فقط.')

    tenant = invoice.tenant
    old_lines = list(invoice.lines.select_related('item'))

    _reverse_payments(tenant, invoice)
    _reverse_purchase_invoice_ledger(tenant, invoice)

    allowed = {
        'supplier', 'stock', 'invoice_date', 'payment_method',
        'cash_amount', 'bank_amount', 'bank_reference', 'bank_account', 'notes',
    }
    for field, value in header_data.items():
        if field in allowed:
            setattr(invoice, field, value)

    invoice.lines.all().delete()

    from apps.items.models import Item

    new_lines = []
    for ld in lines_data:
        item = Item.objects.get(id=ld['item_id'], tenant=tenant)
        line = PurchaseInvoiceLine(
            tenant=tenant,
            invoice=invoice,
            item=item,
            quantity=Decimal(str(ld['quantity'])),
            unit_cost=Decimal(str(ld['unit_cost'])),
            tax_rate=Decimal(str(ld.get('tax_rate', 0))),
            unit_factor=Decimal(str(ld.get('unit_factor', 1) or 1)),
            batch_number=ld.get('batch_number', '') or '',
            serial_number=ld.get('serial_number', '') or '',
            expiry_date=ld.get('expiry_date') or None,
        )
        line.calculate()
        new_lines.append(line)

    PurchaseInvoiceLine.objects.bulk_create(new_lines)
    invoice.recalculate_totals()
    invoice.status = 'draft'
    invoice.save()

    # Update item cost prices based on new line unit costs
    hc_mode = getattr(tenant, 'hard_currency_mode', False)
    hc_rate = Decimal(str(tenant.exchange_rate)) if hc_mode and tenant.exchange_rate else None
    for line in new_lines:
        if line.unit_cost and line.unit_cost > 0 and line.item.cost_price != line.unit_cost:
            line.item.cost_price = line.unit_cost
            update_fields = ['cost_price']
            if hc_rate:
                line.item.cost_price_hc = (line.unit_cost / hc_rate).quantize(Decimal('0.0001'))
                update_fields.append('cost_price_hc')
            line.item.save(update_fields=update_fields)

    _adjust_stock_for_purchase_edit(tenant, invoice, old_lines, new_lines)
    confirm_purchase_invoice(invoice, user, reapply_stock=False)
    return invoice


def build_purchase_from_post(tenant, stock, data: dict, lines_data: list, user) -> PurchaseInvoice:
    from apps.items.models import Item
    from apps.suppliers.models import Supplier

    supplier = None
    if data.get('supplier_id'):
        supplier = Supplier.objects.get(id=data['supplier_id'], tenant=tenant)

    bank_account = None
    if data.get('bank_account_id'):
        from apps.bank_accounts.models import BankAccount
        bank_account = BankAccount.objects.get(id=data['bank_account_id'], tenant=tenant, is_active=True)

    invoice = PurchaseInvoice.objects.create(
        tenant=tenant,
        supplier=supplier,
        stock=stock,
        invoice_date=data['invoice_date'],
        payment_method=data.get('payment_method', 'cash'),
        cash_amount=Decimal(str(data.get('cash_amount', 0))),
        bank_amount=Decimal(str(data.get('bank_amount', 0))),
        bank_reference=data.get('bank_reference', ''),
        bank_account=bank_account,
        notes=data.get('notes', ''),
        status='draft',
        created_by=user,
        updated_by=user,
    )

    from apps.items.models import unit_for_item_unit
    for ld in lines_data:
        item = Item.objects.get(id=ld['item_id'], tenant=tenant)
        unit_obj = None
        if ld.get('unit_id'):
            unit_obj = unit_for_item_unit(tenant, ld['unit_id'])
        line = PurchaseInvoiceLine(
            tenant=tenant,
            invoice=invoice,
            item=item,
            quantity=Decimal(str(ld['quantity'])),
            unit_cost=Decimal(str(ld['unit_cost'])),
            tax_rate=Decimal(str(ld.get('tax_rate', 0))),
            unit=unit_obj,
            unit_factor=Decimal(str(ld.get('unit_factor', 1) or 1)),
            batch_number=ld.get('batch_number', '') or '',
            serial_number=ld.get('serial_number', '') or '',
            expiry_date=ld.get('expiry_date') or None,
            created_by=user,
            updated_by=user,
        )
        line.calculate()
        line.save()

    invoice.recalculate_totals()
    invoice.save(update_fields=['subtotal', 'tax_amount', 'grand_total', 'updated_at'])
    return invoice
