from django import template
from django.templatetags.static import static
from django.utils.html import format_html

register = template.Library()


@register.simple_tag
def brand_font_url():
    """رابط خط المستندات (Al Mohanad)، أو '' إن لم يكن في قائمة الملفات المجمّعة: الصفحة العامة لا تسقط بسبب خط."""
    try:
        return static('brand/almohanad-regular.ttf')
    except ValueError:
        return ''


@register.simple_tag
def print_size_style(tenant):
    """<style> حجم خط المطبوعات الذي اختاره المشترك. يوضع بعد ملفات CSS."""
    from apps.core.print_size import print_css
    css = print_css(tenant)
    return format_html('<style>{}</style>', css) if css else ''
