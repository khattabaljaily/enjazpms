"""
حرس مدخلات أمر الشراء (اختبار خطاب 2026-12-05): كان الأمر يقبل كمية سالبة فينقص المخزون بالشراء،
وتكلفة وضريبة سالبتين، وكمية صفراً بأمر مؤكد بلا بضاعة. القواعد صلبة لكل المستخدمين.
"""
from decimal import Decimal

ZERO = Decimal('0')


def _check(number, label):
    if not number.is_finite():
        raise ValueError(f'قيمة «{label}» ليست رقماً صالحاً.')
    return number


def validate_purchase_input(lines_data, payment_method, cash_amount, bank_amount):
    """يرفع ValueError برسالة عربية إن كان في أمر الشراء ما لا يقبله المنطق."""
    for amount, label in ((cash_amount, 'المبلغ النقدي'), (bank_amount, 'المبلغ البنكي')):
        if _check(amount, label) < ZERO:
            raise ValueError(f'«{label}» لا يمكن أن يكون سالباً.')
    total = ZERO
    for ld in lines_data:
        qty = _check(ld['quantity'], 'الكمية')
        cost = _check(ld['unit_cost'], 'سعر الشراء')
        tax = _check(ld['tax_rate'], 'الضريبة')
        factor = _check(ld['unit_factor'], 'معامل الوحدة')
        if qty <= ZERO:
            raise ValueError('كمية البند يجب أن تكون أكبر من الصفر.')
        if cost < ZERO:
            raise ValueError('سعر الشراء لا يمكن أن يكون سالباً.')
        if tax < ZERO or tax > Decimal('100'):
            raise ValueError('نسبة الضريبة يجب أن تكون بين 0 و100.')
        if factor <= ZERO:
            raise ValueError('معامل الوحدة يجب أن يكون أكبر من الصفر.')
        from apps.core.numbers import check_capacity
        check_capacity(qty, factor, cost, ld.get('name') or 'البند')
        total += qty * cost * (Decimal('100') + tax) / Decimal('100')
    if payment_method == 'mixed' and cash_amount + bank_amount > total + Decimal('0.01'):
        raise ValueError('مجموع المبلغين النقدي والبنكي أكبر من إجمالي أمر الشراء.')
