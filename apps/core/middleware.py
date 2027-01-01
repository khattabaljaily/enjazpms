"""
Core Middleware - الوسائط الأساسية
"""
from zoneinfo import ZoneInfo  # بدل pytz: لا يدعمه Django 5 (توقيت LMT خاطئ مع make_aware)
from django.shortcuts import redirect, render
from django.urls import reverse
from django.core.cache import cache
from django.utils import timezone
from apps.core.models import Tenant, current_ai_paused, current_branch_id

# الخروج من «دخول كمدير المشترك» متاح مهما كانت حالة المشترك (منتهٍ، معلّق، بانتظار الاعتماد، لم يقبل الاتفاقية)،
# وإلا بقي المشرف العام عالقاً في حساب المشترك. الـ view نفسه لا يفعل شيئاً لمن لم يدخل بهذه الخاصية.
EXIT_IMPERSONATION_PATH = '/accounts/exit-impersonation/'


class MaintenanceModeMiddleware:
    """
    يتحقق من وضع الصيانة — يعيد توجيه غير السوبر أدمن لصفحة الصيانة
    """

    EXEMPT_PATHS = ['/admin/', '/static/', '/media/', '/accounts/login/', '/accounts/api/login/', '/accounts/logout/',
                    EXIT_IMPERSONATION_PATH]

    def __init__(self, get_response):
        self.get_response = get_response

    def _is_maintenance(self):
        cached = cache.get('platform_maintenance_mode')
        if cached is None:
            try:
                from apps.core.models import PlatformSettings
                ps = PlatformSettings.objects.filter(pk=1).values('maintenance_mode', 'maintenance_message').first()
                if ps:
                    cache.set('platform_maintenance_mode', ps, 60)
                    return ps
            except Exception:
                pass
            return {'maintenance_mode': False, 'maintenance_message': ''}
        return cached

    def __call__(self, request):
        if any(request.path.startswith(p) for p in self.EXEMPT_PATHS):
            return self.get_response(request)

        if request.user.is_authenticated and request.user.is_superuser:
            return self.get_response(request)

        ps = self._is_maintenance()
        if ps.get('maintenance_mode'):
            return render(request, 'core/maintenance.html',
                          {'message': ps.get('maintenance_message', '')}, status=503)

        return self.get_response(request)


class TenantMiddleware:
    """
    Middleware للـ Multi-Tenant
    يحدد الـ Tenant الحالي ويضيفه إلى request
    """
    
    def __init__(self, get_response):
        self.get_response = get_response
    
    def __call__(self, request):
        # Skip middleware for superuser in admin
        if request.path.startswith('/admin/'):
            request.tenant = None
            request.branch = None
            return self.get_response(request)

        # Get tenant from user
        if request.user.is_authenticated:
            if request.user.is_superuser or getattr(request.user, 'is_platform_staff', False):
                request.tenant = None
                request.branch = None

                admin_dashboard_path = reverse('core:admin_dashboard')
                safe_paths = [
                    '/accounts/',
                    '/admin/',
                    admin_dashboard_path,
                    '/tenants/',
                    '/subscription/',
                    '/pricing/',
                    '/reports/',
                    '/subscription-expired/',
                    '/no-tenant/',
                    '/no-permission/',
                    '/pending-approval/',
                    '/settings/',
                    '/static/',
                    '/media/',
                    '/system/',
                    '/support/',
                    '/about/',
                    '/notifications/',
                    '/ai/',
                    '/store/',
                    '/catalog/',
                    '/verify/',
                    '/i/',   # رابط المستند العام المرسل للعميل
                    '/sw.js', '/manifest.json',   # عامل الخدمة والبيان لا يُحوَّلان (KT-42: كان التسجيل يفشل)
                ]
                if not any(request.path.startswith(path) for path in safe_paths):
                    return redirect(admin_dashboard_path)
            else:
                request.tenant = request.user.tenant
                request.branch = request.user.branch

                # Check if tenant is approved, active, and subscription is valid
                if request.tenant:
                    if not request.tenant.is_approved:
                        _pending_allowed = (
                            '/sw.js', '/manifest.json',
                            '/pending-approval/',
                            '/accounts/logout/',
                            EXIT_IMPERSONATION_PATH,
                            '/i/',   # رابط المستند العام المرسل للعميل
                            '/static/',
                            '/media/',
                            '/verify/',
                        )
                        if not any(request.path.startswith(p) for p in _pending_allowed):
                            return redirect('/pending-approval/')
                    elif not request.tenant.is_active or not request.tenant.is_subscription_valid():
                        _expired_allowed = (
                            '/sw.js', '/manifest.json',
                            '/subscription/',
                            '/support/',
                            '/accounts/logout/',
                            EXIT_IMPERSONATION_PATH,
                            '/i/',   # رابط المستند العام المرسل للعميل
                            '/static/',
                            '/media/',
                            '/verify/',
                        )
                        if not any(request.path.startswith(p) for p in _expired_allowed):
                            return redirect('/subscription/')
        else:
            request.tenant = None
            request.branch = None

        # عزل سجلات الفرع تلقائياً (راجع BranchScopedManager) طوال هذا الطلب.
        token = current_branch_id.set(getattr(request.branch, 'id', None))
        ai_token = current_ai_paused.set(bool(getattr(request.tenant, 'ai_paused', False)))
        try:
            return self.get_response(request)
        finally:
            current_ai_paused.reset(ai_token)
            current_branch_id.reset(token)


class CentralPurchasingMiddleware:
    """
    النمط المركزي (Tenant.purchasing_mode == 'central'): المشتريات والموردون وتقاريرهم وحساباتهم
    من اختصاص الإدارة وحدها. هذا السياج يغطي كل شاشات تطبيقي purchases و suppliers (بما فيها
    التقارير وطلبات AJAX) دفعة واحدة:
      - مستخدم الفرع مرفوض مهما كانت صلاحياته؛
      - مستخدم الإدارة يعمل بنطاق المخزن المركزي (request.central_scope = True).
    يتجاوز غيرهما تماماً: لا أثر على الباقتين الأساسية والاحترافية ولا على النمطين الهجين واللامركزي.
    """
    APPS = ('purchases', 'suppliers')

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        tenant = getattr(request, 'tenant', None)
        if tenant is None or not request.user.is_authenticated:
            return None
        match = getattr(request, 'resolver_match', None)
        app_names = getattr(match, 'app_names', None) or []
        if not app_names or app_names[0] not in self.APPS or not tenant.is_central_purchasing():
            return None
        if getattr(request, 'branch', None) is not None:
            from apps.accounts.decorators import _deny
            return _deny(request)
        request.central_scope = True
        return None


class ActiveTenantMiddleware:
    """
    Middleware يتأكد من أن المستخدم لديه tenant نشط
    """
    
    def __init__(self, get_response):
        self.get_response = get_response
        self.exempt_urls = [
            '/accounts/',
            '/admin/',
            '/static/',
            '/media/',
            '/subscription-expired/',
            '/no-tenant/',
            '/store/',
            '/verify/',
            '/i/',   # رابط المستند العام المرسل للعميل
        ]
    
    def __call__(self, request):
        # Check if path is exempt
        path = request.path
        if any(path.startswith(url) for url in self.exempt_urls):
            return self.get_response(request)
        
        # Check if user is authenticated and has tenant
        if request.user.is_authenticated and not request.user.is_superuser:
            if not hasattr(request.user, 'tenant') or not request.user.tenant:
                # User has no tenant, redirect to error page
                return redirect('/no-tenant/')
        
        response = self.get_response(request)
        return response


class ActivityLogMiddleware:
    """
    Logs write operations (POST/DELETE) on tenant API endpoints.
    Only records successful responses (2xx). Runs async-safe via try/except.
    """

    # URL fragments → (action, model_name_ar)
    _PATTERNS = [
        ('/sales/invoices/',       'create',  'SaleInvoice',    'فاتورة مبيعات'),
        ('/sales/returns/',        'create',  'SaleReturn',     'مرتجع مبيعات'),
        ('/sales/quotes/',         'create',  'SaleQuote',      'عرض سعر'),
        ('/purchases/orders/',     'create',  'PurchaseInvoice','فاتورة مشتريات'),
        ('/purchases/returns/',    'create',  'PurchaseReturn', 'مرتجع مشتريات'),
        ('/stocks/transfers/',     'create',  'StockTransfer',  'تحويل مخزون'),
        ('/stocks/stocktakes/',    'create',  'StockTake',      'جرد مخزون'),
        ('/items/',                'create',  'Item',           'صنف'),
        ('/customers/',            'create',  'Customer',       'عميل'),
        ('/suppliers/',            'create',  'Supplier',       'مورد'),
        ('/expenses/',             'create',  'Expense',        'مصروف'),
    ]

    # Paths to skip entirely
    _SKIP = ('/static/', '/media/', '/admin/', '/accounts/login', '/accounts/logout',
             '/api/table/', '/api/detail/', '/reports/', '/notifications/')

    def __init__(self, get_response):
        self.get_response = get_response

    def _get_ip(self, request):
        xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
        return xff.split(',')[0].strip() if xff else request.META.get('REMOTE_ADDR')

    def __call__(self, request):
        response = self.get_response(request)

        # Only log for authenticated tenant users on write requests
        if request.method not in ('POST', 'DELETE', 'PUT', 'PATCH'):
            return response
        if not getattr(request, 'user', None) or not request.user.is_authenticated:
            return response
        if request.user.is_superuser:
            return response

        tenant = getattr(request, 'tenant', None)
        if not tenant:
            return response

        # Skip non-200 and certain paths
        if response.status_code not in (200, 201, 204):
            return response
        path = request.path
        if any(path.startswith(s) for s in self._SKIP):
            return response

        # Match pattern
        action, model_name, name_ar = None, '', ''
        for fragment, act, mn, nar in self._PATTERNS:
            if fragment in path:
                action = act
                model_name = mn
                name_ar = nar
                break

        if not action:
            return response

        if request.method == 'DELETE':
            action = 'delete'
        elif request.method in ('PUT', 'PATCH'):
            action = 'update'

        verb = {'create': 'إنشاء', 'update': 'تعديل', 'delete': 'حذف'}.get(action, action)

        try:
            from apps.core.models import ActivityLog
            ActivityLog.objects.create(
                tenant=tenant,
                user=request.user,
                action=action,
                model_name=model_name,
                description=f'{verb} {name_ar}',
                ip_address=self._get_ip(request),
                user_agent=request.META.get('HTTP_USER_AGENT', '')[:500],
            )
        except Exception:
            pass

        return response


class TermsMiddleware:
    """
    يمنع الدخول للنظام حتى يقبل المشترك اتفاقية الاستخدام.
    يُطبَّق على tenant_admin فقط عند أول دخول أو عند تحديث الاتفاقية.
    """

    _EXEMPT = (
        '/accounts/logout/',
        EXIT_IMPERSONATION_PATH,
        '/accounts/login/',
        '/accounts/api/login/',
        '/terms/',
        '/i/',   # رابط المستند العام المرسل للعميل
        '/static/',
        '/media/',
        '/admin/',
        '/subscription/',
        '/no-tenant/',
        '/no-permission/',
        '/pending-approval/',
        '/sw.js',
        '/manifest.json',
        '/verify/',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.conf import settings as dj_settings

        if any(request.path.startswith(p) for p in self._EXEMPT):
            return self.get_response(request)

        if not request.user.is_authenticated:
            return self.get_response(request)

        # Platform staff & superusers are exempt
        if request.user.is_superuser or getattr(request.user, 'is_platform_staff', False):
            return self.get_response(request)

        tenant = getattr(request, 'tenant', None)
        if not tenant:
            return self.get_response(request)

        current_version = dj_settings.TERMS_VERSION
        if tenant.terms_version != current_version or not tenant.terms_accepted_at:
            return redirect('/terms/')

        return self.get_response(request)


class TimezoneMiddleware:
    """
    تفعيل المنطقة الزمنية للمشترك لكل طلب — يجب أن يأتي بعد TenantMiddleware
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        tzname = None
        if hasattr(request, 'tenant') and request.tenant:
            tzname = request.tenant.timezone

        if tzname:
            try:
                timezone.activate(ZoneInfo(tzname))
            except Exception:
                timezone.deactivate()
        else:
            timezone.deactivate()

        response = self.get_response(request)
        timezone.deactivate()
        return response



class MethodNotAllowedPageMiddleware:
    """
    صفحة 405 بتصميم النظام (اختبار خطاب KT-40): فتح رابط مخصص للإرسال فقط (إلغاء دفعة، تأكيد، حذف) من المتصفح
    كان يعطي صفحة بيضاء فارغة (ردّ require_POST بلا محتوى). طلبات JSON تأخذ رسالة JSON.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if response.status_code != 405 or getattr(response, 'streaming', False) or response.content:
            return response
        allow = response.get('Allow', '')
        wants_json = (request.headers.get('X-Requested-With') == 'XMLHttpRequest'
                      or 'application/json' in request.headers.get('Accept', ''))
        if wants_json:
            from django.http import JsonResponse
            new = JsonResponse({'success': False, 'message': 'طريقة الطلب غير مسموحة لهذا الرابط.'}, status=405,
                               json_dumps_params={'ensure_ascii': False})
        else:
            from django.shortcuts import render
            new = render(request, '405.html', status=405)
        if allow:
            new['Allow'] = allow
        return new
