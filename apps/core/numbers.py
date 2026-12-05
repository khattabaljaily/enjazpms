"""قراءة المبالغ من الطلبات بأمان: رقم منتهٍ، وضمن سعة الحقل، وبرسالة عربية بدل خطأ 500 (KT-07/KT-11)."""
from decimal import Decimal, InvalidOperation

MAX_MONEY = Decimal('999999999999.99')   # سعة DecimalField(14, 2)


def parse_money(value, label='المبلغ', *, positive=True, max_value=MAX_MONEY):
    """يعيد Decimal أو يرفع ValueError برسالة تقول للمستخدم ما يصلحه."""
    try:
        number = Decimal(str(value).replace(',', '.').strip())
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f'«{label}» ليس رقماً صالحاً.')
    if not number.is_finite():
        raise ValueError(f'«{label}» ليس رقماً صالحاً.')
    if positive and number <= 0:
        raise ValueError(f'«{label}» يجب أن يكون أكبر من الصفر.')
    if not positive and number < 0:
        raise ValueError(f'«{label}» لا يمكن أن يكون سالباً.')
    if number > max_value:
        raise ValueError(f'«{label}» أكبر من الحد المسموح.')
    return number
