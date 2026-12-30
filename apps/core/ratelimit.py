"""
حد المحاولات (اختبار خطاب KT-04/KT-09): تخمين كلمة المرور، وإغراق البريد، والمساعد الذكي.

الأمثلة:
    if is_limited('reset:ahmed@x.com', limit=3, window=3600):  ...
    record('reset:ahmed@x.com')
المفاتيح تُحفظ في جدول واحد (RateLimitHit) مشترك بين العمليات، والحد منزلق (آخر `window` ثانية).
عنوان العميل الحقيقي: nginx يضيف عنوانه في آخر قيمة من X-Forwarded-For، فنأخذ الأخيرة لا الأولى
(الأولى يكتبها العميل نفسه فيزوّر بها كل محاولة عنواناً جديداً).
"""
import ipaddress
import random
import unicodedata
from datetime import timedelta

from django.utils import timezone

from .models import RateLimitHit

LOOPBACK = {'127.0.0.1', '::1'}


def client_ip(request):
    """عنوان العميل؛ خلف nginx (REMOTE_ADDR محلي) يؤخذ آخر عنوان في X-Forwarded-For."""
    remote = request.META.get('REMOTE_ADDR', '') or ''
    ip = remote
    if remote in LOOPBACK or not remote:   # فارغ = gunicorn على unix socket خلف nginx
        forwarded = [p.strip() for p in (request.META.get('HTTP_X_FORWARDED_FOR', '') or '').split(',') if p.strip()]
        if forwarded:
            ip = forwarded[-1]
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return 'unknown'
    if addr.version == 6:   # عناوين الشبكة /64 الواحدة تُحسب معاً
        return str(ipaddress.ip_network(f'{addr}/64', strict=False).network_address) + '/64'
    return str(addr)


# حين لا يُعرف عنوان العميل الحقيقي (nginx لا يمرّر X-Forwarded-For) يشترك كل الزوار في «عنوان» واحد؛
# فحد العنوان وحده يصير حداً جماعياً: يُوسَّع بهذا المعامل كي لا يقفل غريبٌ الدخول على الجميع.
SHARED_IP_FACTOR = 10


def is_shared_ip(ip):
    """True إن كان العنوان لا يميّز زائراً بعينه (مجهول أو محلي)."""
    return ip == 'unknown' or ip in LOOPBACK


def ip_limit(ip, limit):
    """حد طلبات العنوان الواحد، موسَّعاً إن كان العنوان مشتركاً بين كل الزوار."""
    return limit * SHARED_IP_FACTOR if is_shared_ip(ip) else limit


def normalize_identity(value):
    """اسم الدخول أو البريد بصورة موحدة: Unicode موحد، وأحرف صغيرة، بلا مسافات (فلا يفلت é وİ وحالة الأحرف)."""
    text = unicodedata.normalize('NFKC', str(value or '')).strip().casefold()
    return text[:80]


def _since(window):
    return timezone.now() - timedelta(seconds=window)


def count(key, window):
    return RateLimitHit.objects.filter(key=key, created_at__gte=_since(window)).count()


def is_limited(key, limit, window):
    return count(key, window) >= limit


def record(key):
    RateLimitHit.objects.create(key=key[:190])
    if random.random() < 0.01:   # تنظيف عَرَضي للقديم (أطول نافذة اليوم 72 ساعة: رابط حزمة الأوفلاين)
        RateLimitHit.objects.filter(created_at__lt=timezone.now() - timedelta(days=7)).delete()


def clear(key):
    RateLimitHit.objects.filter(key=key[:190]).delete()


def retry_after_minutes(key, window):
    """كم دقيقة تبقى حتى يُرفع الحد (للرسالة)."""
    oldest = (RateLimitHit.objects.filter(key=key, created_at__gte=_since(window))
              .order_by('created_at').values_list('created_at', flat=True).first())
    if not oldest:
        return 1
    left = (oldest + timedelta(seconds=window) - timezone.now()).total_seconds()
    return max(1, int(left // 60) + 1)


def allow_ip(request, name, limit, window):
    """يسجل محاولة لعنوان الزائر ويعيد False إن تجاوز الحد (للصفحات العامة)."""
    ip = client_ip(request)
    key = f'{name}:{ip}'
    if is_limited(key, ip_limit(ip, limit), window):
        return False
    record(key)
    return True
