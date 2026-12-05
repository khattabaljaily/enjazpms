from decimal import Decimal

from django.db import transaction
from django.utils import timezone as dj_tz

from .models import Treasury, TreasuryMovement


@transaction.atomic
def get_or_create_default_treasury(tenant, user=None):
    """
    الخزينة التي تُسجَّل عليها الحركة النقدية حين لا تُحدَّد خزينة صراحة.
    مستخدم مربوط بفرع: خزينة فرعه (الافتراضية ثم الأقدم) — لا الخزينة
    الافتراضية للمشترك كله، وإلا ذهبت مبيعات/مشتريات الفرع النقدية إلى خزينة
    فرع آخر أو إلى خزينة الإدارة المركزية. خزائن الإدارة المركزية لا تُختار
    هنا أبداً.
    """
    branch = getattr(user, 'branch', None) if user is not None else None
    qs = Treasury.objects.for_tenant(tenant).filter(is_head_office=False, is_hard_currency=False)
    if branch is not None:
        qs = qs.filter(branch=branch)

    treasury = qs.filter(is_default=True).first()
    if treasury:
        return treasury

    treasury = qs.filter(is_active=True).order_by('id').first() or qs.order_by('id').first()
    if treasury:
        if not treasury.is_default and branch is None:
            treasury.is_default = True
            treasury.updated_by = user
            treasury.save(update_fields=['is_default', 'updated_by', 'updated_at'])
        return treasury

    return Treasury.objects.create(
        tenant=tenant,
        branch=branch,
        name=f'خزينة {branch.name}' if branch is not None else 'الخزينة الرئيسية',
        code='MAIN',
        is_default=branch is None,
        is_active=True,
        created_by=user,
        updated_by=user,
    )


@transaction.atomic
def post_treasury_movement(
    tenant,
    movement_type,
    amount,
    date,
    reference_type='',
    reference_id=None,
    description='',
    user=None,
    treasury=None,
):
    amount = Decimal(str(amount or 0))
    if amount <= 0:
        return None

    if treasury is None:
        treasury = get_or_create_default_treasury(tenant, user=user)
    treasury = Treasury.objects.select_for_update().get(pk=treasury.pk)

    signed_amount = amount if movement_type in ('receipt', 'adjustment') else -amount
    next_balance = (treasury.current_balance or Decimal('0')) + signed_amount

    if movement_type == 'disbursement' and next_balance < 0:
        raise ValueError(
            f"رصيد الخزينة غير كافٍ. الرصيد الحالي: {treasury.current_balance or Decimal('0')} والمطلوب صرفه: {amount}."
        )

    movement = TreasuryMovement.objects.create(
        tenant=tenant,
        treasury=treasury,
        movement_type=movement_type,
        amount=amount,
        movement_date=date,
        description=description,
        reference_type=reference_type,
        reference_id=reference_id,
        running_balance=next_balance,
        created_by=user,
        updated_by=user,
    )

    treasury.current_balance = next_balance
    treasury.updated_by = user
    treasury.save(update_fields=['current_balance', 'updated_by', 'updated_at'])
    return movement


def post_treasury_receipt(tenant, amount, date, reference_type='', reference_id=None, description='', user=None, treasury=None):
    return post_treasury_movement(
        tenant=tenant,
        movement_type='receipt',
        amount=amount,
        date=date,
        reference_type=reference_type,
        reference_id=reference_id,
        description=description,
        user=user,
        treasury=treasury,
    )


def post_treasury_disbursement(tenant, amount, date, reference_type='', reference_id=None, description='', user=None, treasury=None):
    return post_treasury_movement(
        tenant=tenant,
        movement_type='disbursement',
        amount=amount,
        date=date,
        reference_type=reference_type,
        reference_id=reference_id,
        description=description,
        user=user,
        treasury=treasury,
    )


def recalculate_treasury_running_balances(tenant, treasury, user=None):
    """Recalculate running_balance for every movement of a treasury in chronological order."""
    movements = list(
        TreasuryMovement.objects.for_tenant(tenant)
        .filter(treasury=treasury)
        .order_by('movement_date', 'id')
    )
    running = Decimal('0')
    for mv in movements:
        if mv.movement_type in ('receipt', 'adjustment'):
            running += mv.amount
        else:
            running -= mv.amount
        mv.running_balance = running
        mv.save(update_fields=['running_balance'])

    treasury_obj = Treasury.objects.select_for_update().get(pk=treasury.pk)
    treasury_obj.current_balance = running
    if user:
        treasury_obj.updated_by = user
    treasury_obj.save(update_fields=['current_balance', 'updated_by', 'updated_at'])
    return running


@transaction.atomic
def set_opening_balance(tenant, treasury, amount, date, user=None):
    """Create or update the opening-balance adjustment movement for a treasury."""
    amount = Decimal(str(amount or 0))

    existing = TreasuryMovement.objects.for_tenant(tenant).filter(
        treasury=treasury,
        reference_type='opening_balance',
    ).first()

    if existing:
        if amount == 0:
            existing.delete()
        else:
            existing.amount = amount
            existing.movement_date = date
            if user:
                existing.updated_by = user
            existing.save(update_fields=['amount', 'movement_date', 'updated_by', 'updated_at'])
    else:
        if amount == 0:
            return None
        TreasuryMovement.objects.create(
            tenant=tenant,
            treasury=treasury,
            movement_type='adjustment',
            amount=amount,
            movement_date=date,
            description='رصيد افتتاحي',
            reference_type='opening_balance',
            running_balance=Decimal('0'),  # will be fixed by recalculate below
            created_by=user,
            updated_by=user,
        )

    recalculate_treasury_running_balances(tenant, treasury, user=user)
    return TreasuryMovement.objects.for_tenant(tenant).filter(
        treasury=treasury, reference_type='opening_balance'
    ).first()


@transaction.atomic
def post_treasury_transfer(
    tenant,
    from_treasury,
    to_treasury,
    from_amount,
    to_amount,
    exchange_rate,
    transfer_date,
    notes='',
    user=None,
):
    """يُنشئ تحويلاً بين خزينتين: خصم من المصدر وإيداع في الوجهة."""
    from .models import TreasuryTransfer
    from apps.core.transfer_rules import check_transfer

    if from_treasury.pk == to_treasury.pk:
        raise ValueError('لا يمكن التحويل إلى الخزينة نفسها.')
    from_hc, to_hc = bool(from_treasury.is_hard_currency), bool(to_treasury.is_hard_currency)
    # محلي ← صعب: المبلغ ÷ السعر؛ صعب ← محلي: المبلغ × السعر (كما تحسب الواجهة)
    from_amount, to_amount, exchange_rate = check_transfer(
        from_amount, to_amount, exchange_rate,
        # النوع نفسه والعملة نفسها (المراجع الثاني B9: خزينتا عملة صعبة بعملتين مختلفتين تحتاجان سعر صرف)
        same_kind=(from_hc == to_hc and (from_treasury.currency or '') == (to_treasury.currency or '')),
        expected_to=(lambda a, r: a / r) if (not from_hc and to_hc) else (lambda a, r: a * r))

    from_currency = from_treasury.currency or tenant.currency
    to_currency = to_treasury.currency or tenant.currency
    desc_out = f'تحويل إلى {to_treasury.name} ({to_amount} {to_currency}) — سعر الصرف: {exchange_rate}'
    desc_in = f'تحويل من {from_treasury.name} ({from_amount} {from_currency}) — سعر الصرف: {exchange_rate}'

    mv_out = post_treasury_movement(
        tenant=tenant, movement_type='disbursement',
        amount=from_amount, date=transfer_date,
        description=desc_out, reference_type='transfer',
        user=user, treasury=from_treasury,
    )
    mv_in = post_treasury_movement(
        tenant=tenant, movement_type='receipt',
        amount=to_amount, date=transfer_date,
        description=desc_in, reference_type='transfer',
        user=user, treasury=to_treasury,
    )

    transfer = TreasuryTransfer.objects.create(
        tenant=tenant,
        from_treasury=from_treasury,
        to_treasury=to_treasury,
        from_amount=from_amount,
        to_amount=to_amount,
        exchange_rate=exchange_rate,
        transfer_date=transfer_date,
        notes=notes,
        from_movement=mv_out,
        to_movement=mv_in,
        created_by=user,
        updated_by=user,
    )
    return transfer


@transaction.atomic
def cancel_treasury_transfer(transfer, user=None):
    """
    إلغاء موثّق لتحويل قائم — نفس نمط cancel_expense/cancel_sale_invoice:
    لا حذف ولا تعديل للحركتين الأصليتين (تبقيان للأرشيف/التدقيق)، بدلاً من
    ذلك تُسجَّل حركتان عكسيتان جديدتان بمرجع مميّز 'transfer_cancel'.
    الإيداع العكسي في from_treasury لا سقف له، لكن الصرف العكسي من
    to_treasury يمر عبر post_treasury_movement فيرث حمايتها من السحب على
    المكشوف تلقائياً — لو صُرف المبلغ فعلاً في مكان آخر، الإلغاء يُرفض
    بنفس رسالة الخطأ الحالية بدل عطل غير متوقع.
    """
    if transfer.is_cancelled:
        raise ValueError('هذا التحويل ملغى بالفعل.')

    today = dj_tz.localdate()
    post_treasury_movement(
        tenant=transfer.tenant, movement_type='receipt', amount=transfer.from_amount,
        date=today, reference_type='transfer_cancel', reference_id=transfer.id,
        description=f'إلغاء تحويل رقم {transfer.id} — إلى {transfer.from_treasury.name}',
        user=user, treasury=transfer.from_treasury,
    )
    post_treasury_movement(
        tenant=transfer.tenant, movement_type='disbursement', amount=transfer.to_amount,
        date=today, reference_type='transfer_cancel', reference_id=transfer.id,
        description=f'إلغاء تحويل رقم {transfer.id} — من {transfer.to_treasury.name}',
        user=user, treasury=transfer.to_treasury,
    )

    transfer.is_cancelled = True
    transfer.cancelled_at = dj_tz.now()
    transfer.cancelled_by = user
    transfer.updated_by = user
    transfer.save(update_fields=['is_cancelled', 'cancelled_at', 'cancelled_by', 'updated_by', 'updated_at'])
    return transfer
