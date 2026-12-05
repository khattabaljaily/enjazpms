"""
سياسة الأسعار والخصم في المبيعات: مرجع واحد تمرّ به كل مسارات إنشاء فاتورة البيع وتعديلها
وعرض السعر ونقطة البيع ومزامنة الأوفلاين، فلا يبقى مسار بلا تحقق.

القواعد الصلبة (لكل المستخدمين، ولا تُتجاوز بأي صلاحية):
  - الكمية أكبر من الصفر؛ وسعر الوحدة والخصم والضريبة ليست سالبة؛ والضريبة لا تتجاوز 100.
  - الخصم على الفاتورة ليس سالباً؛ ومبالغ الدفع ليست سالبة.
  - كل رقم منتهٍ (لا NaN ولا Infinity).

قاعدة الخصم (قرار المالك 2026-12-05):
  - من يملك صلاحية «الخصم الحر» (free_discount) يخصم كما يشاء ولو جاوز 100%.
    تُمنح افتراضياً لمدير النشاط، ولغيره عبر مجموعة صلاحيات.
  - من لا يملكها يحكمه «أدنى سعر بيع» في الصنف: لا يقل صافي سعر الوحدة بعد خصم السطر
    عنه، ولا يقل صافي الفاتورة بعد خصمها عن مجموع حدود أصنافها.

كل رسالة بالعربية الفصحى وتقول للمستخدم ما يفعله (لا نص استثناء تقني).
"""
from decimal import Decimal

FREE_DISCOUNT_PERMISSION = 'free_discount'
HUNDRED = Decimal('100')
ZERO = Decimal('0')


def can_free_discount(user):
    """هل يملك المستخدم «الخصم الحر»؟ (المشرف العام يملكه دائماً)."""
    if user is None or not getattr(user, 'is_authenticated', False):
        return False
    return bool(user.is_superuser or user.has_perm_key(FREE_DISCOUNT_PERMISSION))


def _number(value, label, default='0'):
    """يحوّل القيمة إلى Decimal منتهٍ أو يرفع ValueError برسالة عربية."""
    from decimal import InvalidOperation
    raw = default if value is None or value == '' else value
    try:
        number = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        raise ValueError(f'قيمة «{label}» ليست رقماً صالحاً.')
    if not number.is_finite():
        raise ValueError(f'قيمة «{label}» ليست رقماً صالحاً.')
    return number


def validate_header_amounts(header):
    """مبالغ الدفع والخصم على مستوى الفاتورة: أرقام منتهية وغير سالبة."""
    for key, label in (('cash_amount', 'المبلغ النقدي'), ('bank_amount', 'المبلغ البنكي'),
                       ('invoice_discount_value', 'خصم الفاتورة'), ('discount_value', 'خصم الفاتورة')):
        if key in header and _number(header.get(key), label) < ZERO:
            raise ValueError(f'«{label}» لا يمكن أن يكون سالباً.')


def validate_lines(lines_data, tenant, user, header=None, check_min_price=True):
    """
    يتحقق من بنود فاتورة أو عرض سعر قبل إنشاء أي شيء.
    lines_data: قائمة dict فيها item_id وquantity وunit_price وdiscount_percent وtax_rate وunit_factor.
    header: رأس الفاتورة (للخصم على الفاتورة)، أو None.
    """
    from apps.items.models import Item

    header = header or {}
    validate_header_amounts(header)
    free = can_free_discount(user)
    items = {i.pk: i for i in Item.objects.filter(
        tenant=tenant, pk__in=[ld['item_id'] for ld in lines_data])}

    net_total = ZERO
    floor_total = ZERO
    for ld in lines_data:
        item = items.get(int(ld['item_id']))
        if item is None:
            raise ValueError('أحد الأصناف المختارة غير موجود.')
        name = item.name
        qty = _number(ld.get('quantity'), f'كمية «{name}»')
        price = _number(ld.get('unit_price'), f'سعر «{name}»')
        disc = _number(ld.get('discount_percent'), f'خصم «{name}»')
        tax = _number(ld.get('tax_rate'), f'ضريبة «{name}»', default=item.tax_rate)
        factor = _number(ld.get('unit_factor'), f'وحدة «{name}»', default='1') or Decimal('1')
        if qty <= ZERO:
            raise ValueError(f'كمية «{name}» يجب أن تكون أكبر من الصفر.')
        from apps.core.numbers import check_capacity
        check_capacity(qty, factor if factor > ZERO else Decimal('1'), abs(price), name)
        if price < ZERO:
            raise ValueError(f'سعر «{name}» لا يمكن أن يكون سالباً.')
        if disc < ZERO:
            raise ValueError(f'خصم «{name}» لا يمكن أن يكون سالباً.')
        if tax < ZERO or tax > HUNDRED:
            raise ValueError(f'نسبة ضريبة «{name}» يجب أن تكون بين 0 و100.')
        if factor <= ZERO:
            raise ValueError(f'معامل وحدة «{name}» يجب أن يكون أكبر من الصفر.')

        net_unit = price * (HUNDRED - disc) / HUNDRED
        line_floor = (item.min_selling_price or ZERO) * factor
        if check_min_price and not free:
            if net_unit < ZERO or (line_floor > ZERO and net_unit < line_floor):
                limit = line_floor if line_floor > ZERO else ZERO
                raise ValueError(
                    f'لا يمكن بيع «{name}» بأقل من أدنى سعر بيع ({limit:.2f}). '
                    f'الخصم الحر صلاحية تمنحها إدارة النشاط.')
        net_total += qty * max(net_unit, ZERO)
        floor_total += qty * line_floor

    if check_min_price and not free:
        dtype = header.get('invoice_discount_type') or header.get('quote_discount_type') or header.get('discount_type') or 'percent'
        dval = _number(header.get('invoice_discount_value', header.get('quote_discount_value', header.get('discount_value'))),
                       'خصم الفاتورة')
        inv_discount = net_total * dval / HUNDRED if dtype == 'percent' else dval
        if inv_discount > net_total or (net_total - inv_discount) < floor_total:
            raise ValueError('خصم الفاتورة يُنزل صافيها عن مجموع أدنى أسعار البيع لأصنافها. '
                             'الخصم الحر صلاحية تمنحها إدارة النشاط.')
