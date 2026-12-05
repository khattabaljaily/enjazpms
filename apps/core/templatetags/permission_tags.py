"""
Custom template tags للتحقق من الصلاحيات
"""

import json

from django import template
from django.utils.safestring import mark_safe

register = template.Library()


@register.filter
def has_perm_key(user, permission_key):
    """
    فلتر Django: التحقق من وجود صلاحية محددة لدى المستخدم

    الاستخدام في الـ Template:
        {% if user|has_perm_key:'view_quotes' %}
            <a href="/quotes/">الاقتباسات</a>
        {% endif %}
    """
    if not user or not hasattr(user, 'has_perm_key'):
        return False
    return user.has_perm_key(permission_key)


@register.simple_tag(takes_context=True)
def user_perm_keys_json(context):
    """Return JSON array of all permission keys for the current user (for JS injection)."""
    request = context.get('request')
    if not request or not hasattr(request, 'user') or not request.user.is_authenticated:
        return mark_safe('[]')
    user = request.user
    if not hasattr(user, 'get_permission_keys'):
        return mark_safe('[]')
    return mark_safe(json.dumps(list(user.get_permission_keys())))


@register.filter(name='js_json')
def js_json(value):
    """
    JSON داخل <script> بأمان (اختبار خطاب KT-01): كانت القوالب تطبع json.dumps(...) بـ|safe، ومعه
    اسم مثل </script><script>... يغلق السكربت وينفّذ كود المهاجم عند المالك. هنا يُهرَّب < و> و& وفاصلا
    الأسطر Unicode إلى \\uXXXX فيبقى النص بيانات ولا يخرج من السكربت. القيمة النصية تُعدّ JSON جاهزاً،
    وغيرها يُحوَّل بـjson.dumps.
    """
    import json as _json
    from django.utils.safestring import mark_safe as _mark_safe
    text = value if isinstance(value, str) else _json.dumps(value, ensure_ascii=False, default=str)
    for raw, escaped in (('<', '\\u003c'), ('>', '\\u003e'), ('&', '\\u0026'),
                         ('\u2028', '\\u2028'), ('\u2029', '\\u2029')):
        text = text.replace(raw, escaped)
    return _mark_safe(text)
