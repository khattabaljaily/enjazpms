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


# حدود سعة أعمدة القاعدة (KT-12): كمية أكبر منها كانت تصل إلى MySQL فيرفضها بخطأ تقني
# حركة المخزون تُحفظ بالوحدة الأساسية في عمود 12 رقماً منها 4 بعد الفاصلة ⇒ أقل من 10^8
MAX_BASE_QUANTITY = Decimal('99999999')
# المبالغ في أعمدة 14 رقماً منها 2 بعد الفاصلة ⇒ أقل من 10^12
MAX_AMOUNT = Decimal('999999999999')


def check_capacity(quantity, factor, unit_amount, name):
    """يرفع ValueError برسالة عربية إن تجاوزت الكمية أو إجمالي البند سعة النظام."""
    if quantity * factor > MAX_BASE_QUANTITY:
        raise ValueError(f'كمية «{name}» أكبر من الحد الذي يقبله النظام ({MAX_BASE_QUANTITY:,.0f} وحدة).')
    if unit_amount > MAX_AMOUNT or quantity * unit_amount > MAX_AMOUNT:
        raise ValueError(f'إجمالي بند «{name}» أكبر من الحد الذي يقبله النظام.')
