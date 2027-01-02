from decimal import Decimal

from django.db import transaction

from apps.core.locking import lock_status
from apps.treasury.services import post_treasury_disbursement, post_treasury_movement
from apps.bank_accounts.services import post_bank_account_disbursement, post_bank_account_movement


def validate_expense_account(expense):
    """
    يتحقق من حساب سداد المصروف قبل أي حركة مالية:
      - العملة: المصروف بالعملة المحلية للمشترك، فالخزينة/الحساب البنكي يطابقانها (لا خصم 100 جنيه من حساب دولار).
      - نسخة المؤسسات: مصروف الإدارة (بلا فرع) يُسدَّد من خزائن/حسابات الإدارة المركزية فقط، ومصروف الفرع من
        خزائن/حسابات ذلك الفرع فقط.
      - كفاية الرصيد يفحصها ترحيل الحركة نفسه (post_*_disbursement) بالرسالة المعتادة.
    """
    tenant = expense.tenant
    if expense.payment_method == expense.PAYMENT_CASH:
        account, kind = expense.treasury, 'الخزينة'
    elif expense.payment_method == expense.PAYMENT_BANK:
        account, kind = expense.bank_account, 'الحساب البنكي'
    else:
        return
    if account is None:
        if tenant.is_enterprise() and expense.branch_id is None:
            raise ValueError('اختر خزينة أو حساباً بنكياً من حسابات الإدارة المركزية.')
        return  # غير المؤسسات: الخزينة الافتراضية كالمعتاد
    local = (tenant.currency or '').strip()
    account_currency = (account.currency or tenant.currency or '').strip()
    if account_currency != local:
        raise ValueError(
            f'عملة {kind} «{account.name}» هي {account_currency} بينما المصروفات تُسجَّل بالعملة المحلية {local}؛ '
            'اختر حساباً بنفس العملة.')
    if tenant.is_enterprise():
        # حساب بلا فرع وغير إداري (قديم/يتيم) لا يُرفض؛ المرفوض فقط حساب يخص الجهة الأخرى بوضوح.
        if expense.branch_id is None and account.branch_id is not None and not account.is_head_office:
            raise ValueError(f'مصروف الإدارة المركزية يُسدَّد من {kind} تابع للإدارة المركزية فقط.')
        if expense.branch_id is not None and (account.is_head_office or account.branch_id not in (None, expense.branch_id)):
            raise ValueError(f'مصروف الفرع يُسدَّد من {kind} تابع لنفس الفرع فقط.')


@transaction.atomic
def confirm_expense(expense, user=None):
    """
    Confirm an expense.
    Cash payments deduct from the linked treasury; bank payments deduct from the linked bank account.
    """
    lock_status(expense)
    if expense.status != expense.STATUS_DRAFT:
        raise ValueError('المصروف ليس في حالة مسودة.')
    validate_expense_account(expense)

    if expense.payment_method == expense.PAYMENT_CASH:
        movement = post_treasury_disbursement(
            tenant=expense.tenant,
            amount=expense.amount,
            date=expense.expense_date,
            reference_type='expense',
            reference_id=expense.pk,
            description=f'مصروف {expense.code}: {expense.description}',
            user=user,
            treasury=expense.treasury,
        )
        expense.treasury_movement = movement
        expense.bank_account_movement = None
    elif expense.payment_method == expense.PAYMENT_BANK:
        movement = post_bank_account_disbursement(
            tenant=expense.tenant,
            amount=expense.amount,
            date=expense.expense_date,
            reference_type='expense',
            reference_id=expense.pk,
            description=f'مصروف {expense.code}: {expense.description}',
            user=user,
            bank_account=expense.bank_account,
        )
        expense.bank_account_movement = movement
        expense.treasury_movement = None
    else:
        expense.treasury_movement = None
        expense.bank_account_movement = None

    expense.status = expense.STATUS_CONFIRMED
    expense.updated_by = user
    expense.save(update_fields=['status', 'treasury_movement', 'bank_account_movement', 'updated_by', 'updated_at'])
    return expense


@transaction.atomic
def cancel_expense(expense, user=None):
    """
    Cancel a confirmed expense: reverse the treasury or bank account movement.
    """
    lock_status(expense)
    if expense.status not in (expense.STATUS_DRAFT, expense.STATUS_CONFIRMED):
        raise ValueError('لا يمكن إلغاء مصروف بهذه الحالة.')

    if expense.treasury_movement:
        # Reverse: receipt back to treasury
        post_treasury_movement(
            tenant=expense.tenant,
            movement_type='receipt',
            amount=expense.amount,
            date=expense.expense_date,
            reference_type='expense_cancel',
            reference_id=expense.pk,
            description=f'إلغاء مصروف {expense.code}',
            user=user,
            treasury=expense.treasury_movement.treasury,
        )
        expense.treasury_movement = None

    if expense.bank_account_movement:
        # Reverse: receipt back to bank account
        post_bank_account_movement(
            tenant=expense.tenant,
            movement_type='receipt',
            amount=expense.amount,
            date=expense.expense_date,
            reference_type='expense_cancel',
            reference_id=expense.pk,
            description=f'إلغاء مصروف {expense.code}',
            user=user,
            bank_account=expense.bank_account_movement.bank_account,
        )
        expense.bank_account_movement = None

    expense.status = expense.STATUS_CANCELLED
    expense.updated_by = user
    expense.save(update_fields=['status', 'treasury_movement', 'bank_account_movement', 'updated_by', 'updated_at'])
    return expense
