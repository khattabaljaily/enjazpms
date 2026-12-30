"""أرقام الهواتف بالصيغة الدولية التي يطلبها رابط واتساب (أرقام فقط تبدأ بمفتاح الدولة)."""
import re
import unicodedata

from .constants import DEFAULT_COUNTRY

# البلد → (مفتاح الدولة، أقل وأكثر عدد أرقام للرقم المحلي بلا الصفر الأول)
DIAL = {
    DEFAULT_COUNTRY: ('249', 9, 9), 'مصر': ('20', 9, 10), 'المملكة العربية السعودية': ('966', 9, 9),
    'الإمارات العربية المتحدة': ('971', 8, 9), 'الكويت': ('965', 8, 8), 'قطر': ('974', 8, 8),
    'البحرين': ('973', 8, 8), 'عمان': ('968', 8, 8), 'الأردن': ('962', 8, 9), 'فلسطين': ('970', 8, 9),
    'لبنان': ('961', 7, 8), 'سوريا': ('963', 8, 9), 'العراق': ('964', 8, 10), 'اليمن': ('967', 7, 9),
    'المغرب': ('212', 9, 9), 'الجزائر': ('213', 8, 9), 'تونس': ('216', 8, 8), 'ليبيا': ('218', 8, 9),
    'موريتانيا': ('222', 8, 8), 'الصومال': ('252', 7, 9), 'جيبوتي': ('253', 8, 8), 'جزر القمر': ('269', 7, 7),
}


def dial_code(country):
    return DIAL.get((country or '').strip(), ('', 0, 0))[0]


def international(phone, country):
    """'0912345678' في البلد الافتراضي → '249912345678'. يعيد '' إن لم يكن الرقم صالحاً."""
    first = re.split(r'[/,،؛;|\n]', str(phone or '').strip())[0]
    text = ''.join(str(unicodedata.digit(c)) if c.isdigit() else c for c in first).strip()
    digits = re.sub(r'\D', '', text)
    if not digits:
        return ''
    if re.sub(r'[^\d+]', '', text).startswith('+'):
        full = digits
    elif digits.startswith('00'):
        full = digits[2:]
    else:
        code, low, high = DIAL.get((country or '').strip(), ('', 0, 0))
        if not code:
            return ''       # بلد غير معروف: يلزم كتابة الرقم بمفتاح الدولة
        rest = digits[len(code):].lstrip('0')
        if digits.startswith(code) and low <= len(rest) <= high:
            full = code + rest
        else:
            local = digits.lstrip('0')
            if not low <= len(local) <= high:
                return ''
            full = code + local
    return full if 8 <= len(full) <= 15 and not full.startswith('0') else ''
