"""
رسائل الخطأ للمستخدم (اختبار خطاب KT-11).

كانت معالجات `except Exception as e` تعيد نص الاستثناء للمستخدم كما هو، فتصله رسائل مثل:
  (1264, "Out of range value for column 'quantity' at row 1")
  Item matching query does not exist.
  بيانات الدفعة غير صالحة: [<class 'decimal.ConversionSyntax'>]

public_error(exc) يعرض رسالة الاستثناء فقط إن كانت رسالة عربية كتبها النظام نفسه (ValueError برسالة فصحى،
أو ValidationError)، وخالية من أي أثر تقني. وإلا يكتب التفصيل في سجل الأخطاء ويعرض رسالة فصحى عامة.
"""
import logging
import re

from django.core.exceptions import ValidationError

logger = logging.getLogger('apps.errors')

GENERIC = 'تعذّر إتمام العملية بسبب خطأ غير متوقع. حاول مرة أخرى، وإن تكرر فتواصل مع الدعم الفني.'
_ARABIC = re.compile('[؀-ۿ]')
_TECHNICAL = re.compile(
    r"matching query|Cannot delete|foreign key|class '|<class|column|Traceback|IntegrityError|Duplicate entry|OperationalError|"
    r"object has no attribute|NoneType|invalid literal|Out of range|ConversionSyntax|InvalidOperation|"
    r"DoesNotExist|KeyError|TypeError|errno|\(\d{4},|SELECT |INSERT |UPDATE |File \"",
    re.IGNORECASE)


def public_error(exc, fallback=GENERIC):
    """نص آمن يُعرض للمستخدم عن الاستثناء exc."""
    if isinstance(exc, ValidationError):
        text = ' '.join(str(m) for m in exc.messages)
    else:
        text = str(exc) if exc is not None else ''
    if text and _ARABIC.search(text) and not _TECHNICAL.search(text):
        return text
    logger.error('hidden technical error shown to user as a generic message: %r', exc,
                 exc_info=(type(exc), exc, exc.__traceback__) if isinstance(exc, BaseException) else None)
    return fallback
