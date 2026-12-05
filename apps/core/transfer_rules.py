"""
قواعد مبالغ التحويل بين الخزائن أو الحسابات البنكية (KT: تحويل يخلق مالاً).

الخطر الذي تحرسه: كان الخادم يأخذ «المبلغ الواصل» من الطلب كما هو؛ فتحويل 10 بين خزينتين
بالعملة نفسها مع مبلغ واصل 1000 ينقص المصدر 10 ويزيد الوجهة 1000.

  - المبالغ أرقام منتهية وأكبر من الصفر، والمصدر غير الوجهة.
  - العملة نفسها: المبلغ الواصل = المحوَّل تماماً.
  - عملتان مختلفتان: سعر الصرف أكبر من الصفر، والمبلغ الواصل يطابق الناتج المتوقع
    في حدود تقريب الواجهة (الأكبر من هللتين أو نصف بالمئة).
"""
from decimal import Decimal

ZERO = Decimal('0')
CENT = Decimal('0.01')


def _num(value, label):
    from decimal import InvalidOperation
    try:
        number = Decimal(str(value).replace(',', '.'))
    except (InvalidOperation, ValueError):
        raise ValueError(f'«{label}» ليس رقماً صالحاً.')
    if not number.is_finite():
        raise ValueError(f'«{label}» ليس رقماً صالحاً.')
    return number


def check_transfer(from_amount, to_amount, exchange_rate, *, same_kind, expected_to=None):
    """
    يرفع ValueError برسالة عربية إن خالف التحويل القواعد، ويعيد (from, to, rate) أرقاماً Decimal.
    same_kind: True إن كان الطرفان بالعملة نفسها.
    expected_to: دالة (from_amount, rate) -> المبلغ الواصل المتوقع عند اختلاف العملة.
    """
    from_amount = _num(from_amount, 'المبلغ المحوَّل')
    to_amount = _num(to_amount, 'المبلغ الواصل')
    rate = _num(exchange_rate, 'سعر الصرف')
    if from_amount <= ZERO or to_amount <= ZERO:
        raise ValueError('مبلغ التحويل يجب أن يكون أكبر من الصفر.')
    if same_kind:
        if to_amount != from_amount:
            raise ValueError('عند اتحاد العملة يجب أن يساوي المبلغ الواصل المبلغ المحوَّل.')
        return from_amount, to_amount, rate
    if rate <= ZERO:
        raise ValueError('سعر الصرف يجب أن يكون أكبر من الصفر.')
    expected = expected_to(from_amount, rate)
    tolerance = max(CENT * 2, expected * Decimal('0.005'))
    if abs(to_amount - expected) > tolerance:
        raise ValueError(f'المبلغ الواصل لا يطابق سعر الصرف: المتوقع نحو {expected:.2f}.')
    return from_amount, to_amount, rate
