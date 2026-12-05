"""
حد محاولات الدخول (اختبار خطاب KT-04): كان تخمين كلمة المرور بلا أي حد في أي باب دخول
(الدخول، وواجهة الدخول JSON، ولوحة الإدارة، وبوابة المناديب).

ثلاثة أبواب للحد، تُحسب فيها المحاولات الفاشلة فقط:
  - الحساب مع العنوان: 5 كل 15 دقيقة، فالغريب لا يقفل المالك من عنوان آخر.
  - العنوان وحده: 30 كل 15 دقيقة (يتسع لشبكة مشتركة).
  - الحساب وحده: 60 كل ساعة، ضد تخمين موزع على عناوين كثيرة.
ينتهي الحد وحده بمرور المدة، فلا يُقفل صاحب الحساب إلى الأبد. النجاح يصفّر عدّاد الحساب+العنوان.
"""
from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import NoReverseMatch, reverse

from . import ratelimit

WINDOW = 15 * 60


class LoginThrottleMiddleware:
    STATIC_PATHS = ('/accounts/login/', '/accounts/api/login/', '/agents/portal/login/')

    def __init__(self, get_response):
        self.get_response = get_response
        self._paths = None

    def paths(self):
        if self._paths is None:
            paths = set(self.STATIC_PATHS)
            try:
                paths.add(reverse('admin:login'))
            except NoReverseMatch:
                pass
            self._paths = paths
        return self._paths

    @staticmethod
    def _limits():
        return (getattr(settings, 'LOGIN_MAX_PER_ACCOUNT_IP', 5), getattr(settings, 'LOGIN_MAX_PER_IP', 30),
                getattr(settings, 'LOGIN_MAX_PER_ACCOUNT', 60))

    def __call__(self, request):
        if request.method != 'POST' or request.path not in self.paths():
            return self.get_response(request)

        ip = ratelimit.client_ip(request)
        user = ratelimit.normalize_identity(request.POST.get('username') or request.POST.get('email') or '')
        k_pair, k_ip, k_user = f'login:{ip}:{user}', f'login-ip:{ip}', f'login-user:{user}'
        per_pair, per_ip, per_user = self._limits()

        blocked = None
        if ratelimit.is_limited(k_pair, per_pair, WINDOW):
            blocked = (k_pair, WINDOW)
        elif ratelimit.is_limited(k_ip, ratelimit.ip_limit(ip, per_ip), WINDOW):
            blocked = (k_ip, WINDOW)
        elif user and ratelimit.is_limited(k_user, per_user, 3600):
            blocked = (k_user, 3600)
        if blocked:
            return self._too_many(request, ratelimit.retry_after_minutes(*blocked))

        response = self.get_response(request)
        # نجاح الدخول: المستخدم المصادَق عليه هو نفسه صاحب الاسم المرسَل (المراجع الثاني B7: كان أي مستخدم داخل
        # النظام يرسل اسم الضحية فيُصفَّر عدّادها)؛ وبوابة المناديب تضع جلستها دون login() وتحوّل عند صحة البيانات فقط.
        current = getattr(request, 'user', None)
        if request.path.startswith('/agents/portal/'):
            succeeded = 300 <= response.status_code < 400
        else:
            succeeded = bool(current is not None and current.is_authenticated and user
                             and ratelimit.normalize_identity(current.get_username()) == user)
        if succeeded:
            ratelimit.clear(k_pair)
        elif response.status_code in (200, 400, 401, 403):
            ratelimit.record(k_pair)
            ratelimit.record(k_ip)
            if user:
                ratelimit.record(k_user)
        return response

    @staticmethod
    def _too_many(request, minutes):
        message = f'تجاوزت عدد محاولات الدخول المسموح بها. حاول مرة أخرى بعد نحو {minutes} دقيقة.'
        wants_json = (request.path.endswith('/api/login/') or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
                      or request.headers.get('Accept', '').startswith('application/json'))
        if wants_json:
            response = JsonResponse({'success': False, 'message': message}, status=429,
                                    json_dumps_params={'ensure_ascii': False})
        else:
            response = render(request, '429.html', {'message': message}, status=429)
        response['Retry-After'] = str(minutes * 60)
        return response
