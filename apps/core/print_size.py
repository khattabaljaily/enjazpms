"""حجم خط المطبوعات: يختاره المشترك من الإعدادات، ويسري على الطباعة وملف PDF والمستند المرسل للعميل."""

KEY = 'print_font_size'
DEFAULT = 'normal'
# القيمة ← (الاسم في الإعدادات، نسبة التكبير)
SIZES = {
    'small': ('صغير', 0.9),
    'normal': ('عادي', 1),
    'large': ('كبير', 1.15),
    'xlarge': ('كبير جداً', 1.3),
}
CHOICES = [(value, label) for value, (label, _) in SIZES.items()]


def selected(settings_obj):
    value = ((settings_obj.custom_settings if settings_obj else None) or {}).get(KEY)
    return value if value in SIZES else DEFAULT


def update(settings_obj, data):
    """يحفظ الاختيار المرسل من شاشة الإعدادات (بلا save)."""
    value = data.get(KEY)
    if value not in SIZES:
        return
    custom = dict(settings_obj.custom_settings or {})
    if value == DEFAULT:
        custom.pop(KEY, None)
    else:
        custom[KEY] = value
    settings_obj.custom_settings = custom


def print_css(tenant):
    """قاعدة الطباعة للمشترك، أو '' للحجم العادي. zoom يكبّر النص والمسافات معاً ويبقي العرض عرض الورقة."""
    from .models import Settings
    scale = SIZES[selected(Settings.objects.filter(tenant=tenant).only('custom_settings').first())][1] if tenant else 1
    if scale == 1:
        return ''
    return (
        f'@media print{{.print-doc,.printable-scene,.pl-print-header,.pl-main,.pl-print-footer{{zoom:{scale}}}'
        # الجداول العريضة لا تسعها الورقة مكبّرة: سبعة أعمدة بحد أقصى 1.15، وثمانية فأكثر بالحجم العادي
        f'.rpt-kpi-grid{{zoom:{min(1, 1 / scale):.4f}}}'    # أرقام الملخص كبيرة أصلاً، والتكبير يخرجها من مربعاتها
        f'table:has(thead th:nth-child(7)){{zoom:{min(1, 1.15 / scale):.4f}}}'
        # الإجماليات والتذييل داخل جدول المستند، فتستعيد الحجم المختار كاملاً
        f'table:has(thead th:nth-child(7)) .print-end-cell>*{{zoom:{max(1, scale / 1.15):.4f}}}'
        f'table:has(thead th:nth-child(8)){{zoom:{min(1, 1 / scale):.4f}}}}}'
    )
