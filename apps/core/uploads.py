"""
رفع الصور بأمان (اختبار خطاب KT، الركن 3.6): كان `item.image = request.FILES['image']` في مسار «الكتالوج»
يحفظ صفحة HTML باسم photo.jpg كما هي، فيخدمها النظام من نطاقه ويُنفَّذ ما فيها عند من يفتحها؛ وكان رفع الشعار
يثق بترويسة Content-Type التي يكتبها العميل ويقبل SVG (وفيه سكربتات).

  - المحتوى يُفتح بـPillow فعلاً (لا اعتماد على الامتداد ولا الترويسة).
  - الصيغ المسموحة: PNG وJPEG وGIF وWEBP (وICO للأيقونة إن طُلب). SVG وHTML مرفوضان.
  - تُعاد معالجة الصورة فتُحذف بياناتها الوصفية (ومنها موقع GPS)، ويولّد النظام اسمها وامتدادها.
  - حد للحجم والأبعاد.
"""
import io
import uuid

from django.core.files.base import ContentFile
from PIL import Image, UnidentifiedImageError

MAX_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 40_000_000
RASTER = {'PNG', 'JPEG', 'GIF', 'WEBP'}


def clean_image_upload(uploaded, *, allow_ico=False, max_bytes=MAX_BYTES):
    """يعيد ContentFile آمناً أو يرفع ValueError برسالة عربية تقول للمستخدم ما يفعله."""
    if uploaded.size > max_bytes:
        raise ValueError(f'حجم الصورة أكبر من الحد المسموح ({max_bytes // (1024 * 1024)} م.ب).')
    try:
        uploaded.seek(0)
        probe = Image.open(uploaded)
        fmt = (probe.format or '').upper()
        probe.verify()
        uploaded.seek(0)
        img = Image.open(uploaded)
        if img.width * img.height > MAX_PIXELS:
            raise ValueError('أبعاد الصورة كبيرة جداً.')
        img.load()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError):
        raise ValueError('الملف ليس صورة صالحة. ارفع صورة بصيغة PNG أو JPG أو WEBP.')
    allowed = RASTER | ({'ICO'} if allow_ico else set())
    if fmt not in allowed:
        raise ValueError('صيغة الصورة غير مدعومة. ارفع صورة بصيغة PNG أو JPG أو WEBP.')

    out = io.BytesIO()
    if fmt == 'JPEG':
        img.convert('RGB').save(out, 'JPEG', quality=90, optimize=True)   # يُسقط EXIF/GPS
        ext = 'jpg'
    elif fmt == 'ICO':
        img.save(out, 'ICO')
        ext = 'ico'
    else:   # PNG وGIF وWEBP تُحفظ PNG (تبقى الشفافية)، بلا بيانات وصفية
        img.convert('RGBA' if 'A' in img.getbands() or img.mode == 'P' else 'RGB').save(out, 'PNG', optimize=True)
        ext = 'png'
    return ContentFile(out.getvalue(), name=f'{uuid.uuid4().hex}.{ext}')
