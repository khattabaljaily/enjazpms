"""
إعدادات أمان الجلسة والكوكي (اختبار خطاب KT-10).

كانت `SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = False` مكتوبتين ثابتتين، والجلسة 30 يوماً تتجدد مع كل طلب.
الآن تُشتق من وضع التشغيل: في الإنتاج (DEBUG=False) الكوكي Secure وHSTS مفعّل؛ وفي التطوير المحلي عبر http
تبقى كما كانت حتى يعمل الدخول. كل قيمة يمكن تغييرها بمفتاح في secrets.json دون تعديل الكود.
قرار المالك 2026-12-05: مدة الجلسة 12 ساعة من الدخول.
"""

TWELVE_HOURS = 12 * 60 * 60


def security_settings(debug, get_secret):
    production = not debug
    return {
        'SESSION_COOKIE_SECURE': get_secret('SECURE_COOKIES', production),
        'CSRF_COOKIE_SECURE': get_secret('SECURE_COOKIES', production),
        'SESSION_COOKIE_HTTPONLY': True,
        'SESSION_COOKIE_SAMESITE': 'Lax',
        'SESSION_COOKIE_AGE': get_secret('SESSION_COOKIE_AGE', TWELVE_HOURS),
        # مدة مطلقة من الدخول: لا تتجدد مع كل طلب فتصير الجلسة بلا نهاية لمن يبقى نشطاً
        'SESSION_SAVE_EVERY_REQUEST': False,
        # HSTS للنطاق نفسه فقط افتراضياً؛ النطاقات الفرعية الأخرى على enjaztechnology.com قرار منفصل
        'SECURE_HSTS_SECONDS': get_secret('HSTS_SECONDS', 0 if debug else 31536000),
        'SECURE_HSTS_INCLUDE_SUBDOMAINS': get_secret('HSTS_INCLUDE_SUBDOMAINS', False),
        'SECURE_HSTS_PRELOAD': False,
        # التحويل إلى https يتولاه nginx/Cloudflare (KT-S09)؛ يُفعَّل هنا بمفتاح إن أُريد
        'SECURE_SSL_REDIRECT': get_secret('SSL_REDIRECT', False),
        'SECURE_CONTENT_TYPE_NOSNIFF': True,
        'SECURE_REFERRER_POLICY': 'same-origin',
        'X_FRAME_OPTIONS': 'DENY',
    }
