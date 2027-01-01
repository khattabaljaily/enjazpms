"""
Context Processors - معالجات السياق
توفر متغيرات عامة لجميع Templates
"""
from django.utils import timezone
from apps.core.branding import get_brand_name
from apps.core.models import AI_PAUSED_MESSAGE, Settings, TenantCapabilities


def tenant_context(request):
    """
    إضافة معلومات الـ Tenant إلى كل template
    """
    context = {
        'current_tenant': None,
        'tenant_settings': None,
        'tenant_capabilities': None,
        # نطاق الإدارة المركزية (النمط الهجين): يضبطه require_scoped_permission على الطلب.
        'central_scope': bool(getattr(request, 'central_scope', False)),
        # صلاحيات المركزي (view_central_*) تُستبدل بالعادية في الأزرار فقط في النمط الهجين؛
        # في النمط «مركزي» الشاشات نفسها بصلاحياتها المعتادة.
        'central_keys_remap': False,
    }

    if hasattr(request, 'tenant') and request.tenant:
        tenant = request.tenant
        context['current_tenant'] = tenant
        context['central_keys_remap'] = bool(
            context['central_scope'] and not tenant.is_central_purchasing())

        try:
            context['tenant_settings'] = Settings.objects.get(tenant=tenant)
        except Settings.DoesNotExist:
            context['tenant_settings'] = Settings.objects.create(tenant=tenant)

        try:
            context['tenant_capabilities'] = TenantCapabilities.objects.get(tenant=tenant)
        except TenantCapabilities.DoesNotExist:
            caps = TenantCapabilities.from_business_type(tenant)
            caps.save()
            context['tenant_capabilities'] = caps

        try:
            from apps.store.models import OnlineOrder
            pending = OnlineOrder.objects.filter(tenant=tenant, status='pending')
            if getattr(request, 'branch', None) is not None:
                pending = pending.filter(branch=request.branch)   # الفرع يرى عدد طلباته فقط
            context['store_pending_count'] = pending.count() if tenant.plan_allows('store') else 0
        except Exception:
            context['store_pending_count'] = 0

        context['plan_allows_ai'] = tenant.plan_allows('ai_assistant')
        context['ai_paused_message'] = AI_PAUSED_MESSAGE if tenant.ai_paused else ''
        context['plan_allows_store'] = tenant.plan_allows('store')
        context['plan_allows_smart_tips'] = tenant.plan_allows('smart_tips')
        context['plan_allows_agents'] = tenant.plan_allows('agents')

    return context


def app_context(request):
    """
    معلومات عامة عن التطبيق
    """
    return {
        'app_name': get_brand_name(),
        'app_version': '1.0.0',
        'app_description': 'نظام إدارة المخزون ونقاط البيع للصيدليات وشركات توزيع الأدوية',
        'current_year': timezone.localtime().year,
    }


def impersonation_context(request):
    """وضع انتحال الهوية — يُفعّل عندما يسجل المشرف دخوله كمستخدم آخر"""
    impersonator_id = request.session.get('_impersonator_id') if hasattr(request, 'session') else None
    return {'impersonating': bool(impersonator_id)}


def training_context(request):
    """حقن شرح الصفحة الحالي، مع شرح عام للصفحات التي لا تملك ملفًا خاصًا."""
    if not (hasattr(request, 'tenant') and request.tenant):
        return {'training_template': None}
    if request.user.is_superuser:
        return {'training_template': None}
    fallback = 'training/generic.html'
    try:
        match = request.resolver_match
        if not match:
            return {'training_template': fallback, 'training_page_title': 'الصفحة الحالية'}
        namespace = match.namespace or ''
        url_name = match.url_name or ''
        if not namespace or not url_name:
            return {'training_template': fallback, 'training_page_title': 'الصفحة الحالية'}
        candidate = f"training/{namespace}/{url_name}.html"
        from django.template.loader import get_template
        from django.template import TemplateDoesNotExist
        try:
            get_template(candidate)
            return {'training_template': candidate}
        except TemplateDoesNotExist:
            return {'training_template': fallback, 'training_page_title': 'الصفحة الحالية'}
    except Exception:
        return {'training_template': fallback, 'training_page_title': 'الصفحة الحالية'}


def platform_context(request):
    """إعدادات النظام — الإشعار العام ووضع الصيانة"""
    from django.core.cache import cache
    ps = cache.get('platform_settings_ctx')
    if ps is None:
        try:
            from apps.core.models import PlatformSettings
            obj = PlatformSettings.objects.filter(pk=1).values(
                'announcement_active', 'announcement_text', 'announcement_type',
            ).first()
            ps = obj or {}
            cache.set('platform_settings_ctx', ps, 120)
        except Exception:
            ps = {}
    return {'platform_cfg': ps}


def cost_visibility_context(request):
    """can_view_cost / can_view_purchase_prices لإخفاء أعمدة التكلفة في القوالب."""
    from django.utils.functional import SimpleLazyObject
    from apps.accounts.cost_visibility import can_view_cost, can_view_purchase_prices
    user = getattr(request, 'user', None)
    return {
        'can_view_cost': SimpleLazyObject(lambda: can_view_cost(user)),
        'can_view_purchase_prices': SimpleLazyObject(lambda: can_view_purchase_prices(user)),
    }
