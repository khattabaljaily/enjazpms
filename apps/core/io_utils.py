"""
Shared import/export utilities used across all apps.
"""
from apps.core.errors import public_error  # رسائل خطأ بلا نص تقني (KT-11)
import csv
import io
import re
from decimal import Decimal, InvalidOperation
from datetime import datetime

from django.http import HttpResponse


# ── Response helpers ────────────────────────────────────────────────────────

def csv_response(filename: str) -> HttpResponse:
    """Return an HttpResponse ready for CSV download with UTF-8 BOM (Excel-safe)."""
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response.write('﻿')  # single BOM — charset=utf-8 never prepends its own
    return response


# ── حماية التصدير من حقن الصيغ (اختبار خطاب KT-28) ─────────────────────────
# خلية نصية تبدأ بـ = + - @ (أو جدولة/سطر جديد) ينفّذها Excel وLibreOffice صيغةً عند فتح الملف:
# عميل اسمه =HYPERLINK("http://evil/x","اضغط") يصير رابطاً خبيثاً في ملف المالك.
# الحل المعتمد (OWASP): سبق الخلية بفاصلة عليا فتُقرأ نصاً. الأرقام (int/Decimal/float) لا تُمس،
# ولا النص الذي هو رقم صالح كاملاً («-50.00» رصيد سالب) لأن Excel يقرؤه رقماً لا صيغة.
FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r', '\n')
_PLAIN_NUMBER = re.compile(r'^[+-]?(\d{1,3}(,\d{3})+(\.\d*)?|\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?%?$')


def neutralize_formula(value):
    """يعيد القيمة آمنة للكتابة في خلية CSV/Excel: النص الذي يبدأ بمحرف صيغة يُسبق بـ«'»."""
    if not isinstance(value, str) or not value:
        return value
    if value.startswith(FORMULA_PREFIXES) and not _PLAIN_NUMBER.match(value.strip()):
        return "'" + value
    return value


class SafeCsvWriter:
    """غلاف لـcsv.writer يمرّر كل خلية على neutralize_formula. الاستخدام كـcsv.writer تماماً."""

    def __init__(self, fileobj, *args, **kwargs):
        self._writer = csv.writer(fileobj, *args, **kwargs)

    def writerow(self, row):
        return self._writer.writerow([neutralize_formula(v) for v in row])

    def writerows(self, rows):
        for row in rows:
            self.writerow(row)

    @property
    def dialect(self):
        return self._writer.dialect


def safe_csv_writer(fileobj, *args, **kwargs) -> SafeCsvWriter:
    return SafeCsvWriter(fileobj, *args, **kwargs)


def csv_writer(response) -> SafeCsvWriter:
    return SafeCsvWriter(response)


def defuse_workbook_formulas(wb):
    """قبل حفظ ملف Excel: كل خلية حفظها openpyxl صيغةً (نص يبدأ بـ=) تُحوَّل نصاً عادياً،
    فيظهر محتواها كما هو ولا يُنفَّذ. ملفات التصدير والقوالب في النظام لا تحتاج صيغاً."""
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if cell.data_type == 'f':
                    cell.data_type = 's'
    return wb


def xlsx_response(filename: str) -> HttpResponse:
    """Return an HttpResponse ready for an .xlsx attachment download."""
    response = HttpResponse(
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


# ── Parsing helpers ─────────────────────────────────────────────────────────

def parse_uploaded_file(file) -> tuple[list[dict], str | None]:
    """
    Parse an uploaded CSV or Excel file.
    Returns (rows, error_message).
    rows is a list of dicts keyed by the header row values.
    """
    name = file.name.lower()
    if not name.endswith(('.csv', '.xlsx', '.xls')):
        return [], 'نوع الملف غير مدعوم. الرجاء رفع ملف Excel أو CSV'

    try:
        if name.endswith('.csv'):
            decoded = file.read().decode('utf-8-sig')
            decoded = decoded.lstrip('﻿')  # strip any extra BOMs left after decode
            reader = csv.DictReader(io.StringIO(decoded))
            return list(reader), None
        else:
            import openpyxl
            wb = openpyxl.load_workbook(file, data_only=True)
            ws = wb.active
            headers = [
                str(c.value).strip().lstrip('﻿') if c.value is not None else ''
                for c in ws[1]
            ]
            rows = []
            for row in ws.iter_rows(min_row=2, values_only=True):
                if all(v is None for v in row):
                    continue
                rows.append(dict(zip(headers, row)))
            return rows, None
    except Exception as exc:
        return [], public_error(exc, 'تعذّر قراءة الملف: تأكد أنه ملف Excel أو CSV صالح وغير تالف.')


# ── Arabic numeral normalisation ────────────────────────────────────────────

_ARABIC_INDIC = str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')


def _normalize_num(text: str) -> str:
    """Convert Arabic-Indic digits and remove thousands separators."""
    return text.translate(_ARABIC_INDIC).replace(',', '').replace('،', '').strip()


# ── Field extraction ────────────────────────────────────────────────────────

_EMPTY = {'', 'none', 'nan', 'null', 'n/a', '-', '—'}


def _clean_str(val) -> str:
    if val is None:
        return ''
    s = str(val).strip().lstrip('﻿')
    return '' if s.lower() in _EMPTY else s


def get(row: dict, *keys, default='') -> str:
    """Return the first non-empty value matching any of the given keys (Arabic or English)."""
    for key in keys:
        s = _clean_str(row.get(key))
        if s:
            return s
    return default


def smart_get(row: dict, field: str, mapping: dict, *fallback_keys, default='') -> str:
    """
    Extract a field value using AI-generated header mapping first,
    then fall back to direct key lookup via fallback_keys.

    mapping: {actual_file_header: canonical_field_name}  (from smart_map_headers)
    """
    for actual_header, canonical in mapping.items():
        if canonical == field:
            s = _clean_str(row.get(actual_header))
            if s:
                return s
    return get(row, *fallback_keys, default=default)


# ── Type coercions ──────────────────────────────────────────────────────────

def safe_decimal(val, default=Decimal('0')) -> Decimal:
    try:
        return Decimal(_normalize_num(str(val)))
    except (InvalidOperation, ValueError, TypeError):
        return default


def safe_date(val, default=None):
    if val is None:
        return default
    if isinstance(val, datetime):
        return val.date()
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(str(val).strip(), fmt).date()
        except ValueError:
            pass
    return default


def bool_from_str(val) -> bool:
    return _clean_str(val).lower() in ('نعم', 'yes', '1', 'true', 'y', '✓', 'صح', 'صحيح', 'active', 'نشط')


def clean_phone(val) -> str | None:
    """Strip formatting from a phone number; return None if empty."""
    s = re.sub(r'[\s\-().+]', '', _clean_str(val))
    s = _normalize_num(s)
    return s or None


def clean_email(val) -> str | None:
    """Lowercase and strip an email address; return None if empty."""
    s = _clean_str(val).lower()
    return s if '@' in s else None
