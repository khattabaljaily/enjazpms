"""
التحقق من مستندات إنجاز المطبوعة (مطالبة السداد وسند القبض) برمز QR.

الرابط يحمل توقيعاً (HMAC بمفتاح التطبيق السري) على نوع المستند ورقمه، فلا يمكن تخمين رابط مستند آخر مع أن الأرقام
متسلسلة، ولا حاجة لحقل جديد في قاعدة البيانات. الصفحة عامة (بلا تسجيل دخول) وتعرض ما هو مطبوع في المستند نفسه.
"""
import hashlib
import hmac
import logging

from django.conf import settings
from django.urls import reverse

logger = logging.getLogger(__name__)

INVOICE, RECEIPT = 'invoice', 'receipt'
KINDS = (INVOICE, RECEIPT)


# KT-13: كان التوقيع 20 حرفاً ست عشرياً (80 بتاً)؛ صار 32 (128 بتاً). المستندات المطبوعة قبل التغيير تحمل رمزاً
# بالطول القديم ولا يمكن إعادة طبعها عند العميل، فيُقبل الطول القديم فقط لمستند صدر قبل DOC_VERIFY_LEGACY_BEFORE
# (يُضبط في secrets.json بتاريخ النشر)، فلا يفيد استعماله مع المستندات الجديدة.
SIG_LENGTH = 32
LEGACY_SIG_LENGTH = 20
FULL, LEGACY = 'full', 'legacy'


def _digest(kind, number):
    key = settings.SECRET_KEY.encode()
    return hmac.new(key, f'doc-verify:{kind}:{number}'.encode(), hashlib.sha256).hexdigest()


def sign(kind, number):
    return _digest(kind, number)[:SIG_LENGTH]


def check(kind, number, sig):
    """FULL للتوقيع الكامل، وLEGACY للتوقيع القديم الصحيح، وNone لغير ذلك."""
    if kind not in KINDS:
        return None
    sig, digest = str(sig), _digest(kind, number)
    if len(sig) == SIG_LENGTH and hmac.compare_digest(digest[:SIG_LENGTH], sig):
        return FULL
    if len(sig) == LEGACY_SIG_LENGTH and hmac.compare_digest(digest[:LEGACY_SIG_LENGTH], sig):
        return LEGACY
    return None


def legacy_cutoff():
    """آخر تاريخ (حصري) لمستند يُقبل رمزه القديم."""
    import datetime
    value = getattr(settings, 'DOC_VERIFY_LEGACY_BEFORE', '2027-01-01')
    return datetime.date.fromisoformat(str(value))


def is_valid(kind, number, sig):
    return check(kind, number, sig) is not None


def verify_url(kind, number):
    base = settings.PUBLIC_BASE_URL.rstrip('/')
    return base + reverse('core:verify_document', args=[kind, number, sign(kind, number)])


def qr_svg(url):
    """رمز QR كـ SVG مضمَّن، أو '' إن لم تتوفر المكتبة (لا يُمنع طبع المستند بسبب الرمز)."""
    try:
        import segno
    except ImportError:
        logger.warning('segno is not installed: documents are printed without a verification QR')
        return ''
    return segno.make(url, error='m').svg_inline(scale=3, border=0, dark='#222222', omitsize=True, svgclass='qr-svg')
