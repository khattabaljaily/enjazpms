"""
تحويل صفحة طباعة إلى ملف PDF بالتصميم نفسه: المتصفح (Chrome أو Edge) يطبع الصفحة على السيرفر.

الأمان: الصفحة تُبنى في السيرفر من قوالبنا، ثم تُحذف منها السكربتات وتُضمَّن ملفاتها (CSS وخطوط وصور) داخلها،
وتُمنع من أي طلب خارجي بسياسة CSP، فلا يصل المتصفح إلى الشبكة ولا إلى ملفات السيرفر.
"""
import base64
import logging
import mimetypes
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote, unquote, urljoin

from django.conf import settings
from django.contrib.staticfiles import finders
from django.http import HttpResponse

logger = logging.getLogger(__name__)

TIMEOUT = 20        # ثانية لكل ملف؛ مع انتظار الدور أقل من مهلة gunicorn (30)
MAX_PARALLEL = 2    # أقصى عدد متصفحات تعمل معاً على الجهاز كله؛ أقل من عدد عمال gunicorn (3)
SLOT_WAIT = 5       # ثانية انتظار دور

CSP = ("default-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src data:; "
       "base-uri 'none'; form-action 'none'")


# خدمة systemd تعمل بمسار فيه مجلد البيئة الافتراضية فقط، فلا يُعثر على المتصفح ولا على أدوات سكربت تشغيله
SYSTEM_PATH = os.pathsep.join(filter(None, [os.environ.get('PATH'), '' if os.name == 'nt' else '/usr/local/bin:/usr/bin:/bin']))


class PdfError(Exception):
    """تعذر توليد الملف. الرسالة صالحة للعرض للمستخدم."""


def browser_paths():
    """المتصفحات الصالحة على الجهاز بترتيب التفضيل."""
    configured = getattr(settings, 'PDF_BROWSER_PATH', '')
    if configured:
        return [configured] if os.path.exists(configured) else []
    found = [shutil.which(name, path=SYSTEM_PATH) for name in (
        'google-chrome-stable', 'google-chrome', 'chromium', 'chromium-browser', 'microsoft-edge', 'msedge')]
    # نسخة ويندوز: Chrome أولاً، لأن Edge لا ينتج الملف عند تشغيله من خدمة (يخرج بالكود 1002)
    for tail in (r'Google\Chrome\Application\chrome.exe', r'Microsoft\Edge\Application\msedge.exe'):
        for root in ('PROGRAMFILES(X86)', 'PROGRAMFILES', 'LOCALAPPDATA'):
            candidate = os.path.join(os.environ.get(root, ''), tail)
            if os.environ.get(root) and os.path.exists(candidate):
                found.append(candidate)
    return list(dict.fromkeys(filter(None, found)))


def browser_path():
    return next(iter(browser_paths()), None)


# ── تضمين الملفات ─────────────────────────────────────────────────────────

def _prefix(url):
    return '/' + url.strip('/') + '/'


def _local_file(url):
    """مسار الملف المحلي لرابط static أو media، أو None. لا يخرج عن المجلدين المسموحين."""
    path = unquote(url.split('?')[0].split('#')[0])
    static_prefix, media_prefix = _prefix(settings.STATIC_URL), _prefix(settings.MEDIA_URL)
    if path.startswith(static_prefix):
        name, roots = path[len(static_prefix):], [settings.STATIC_ROOT]
        found = None if '..' in name else finders.find(name)
        if found:
            return found
    elif path.startswith(media_prefix):
        name, roots = path[len(media_prefix):], [settings.MEDIA_ROOT]
    else:
        return None
    for root in roots:
        if not root:
            continue
        base = Path(root).resolve()
        full = (base / name).resolve()
        if full.is_relative_to(base) and full.is_file():
            return str(full)
    return None


def _data_uri(path):
    mime = mimetypes.guess_type(path)[0] or 'application/octet-stream'
    return f'data:{mime};base64,' + base64.b64encode(Path(path).read_bytes()).decode()


_CSS_URL = re.compile(r'url\(\s*([\'"]?)(?![\'"]?(?:data:|#))(.*?)\1\s*\)')
_CSS_IMPORT = re.compile(r'@import\s+(?:url\(\s*)?[\'"]?([^\'")\s;]+)[\'"]?\s*\)?\s*;')


@lru_cache(maxsize=64)
def _css(url, path, mtime, depth=0):
    text = Path(path).read_text(encoding='utf-8', errors='ignore')

    def nested(m):
        target = urljoin(url, m.group(1))
        local = _local_file(target)
        return _css(target, local, os.path.getmtime(local), depth + 1) if local and depth < 3 else ''

    def asset(m):
        local = _local_file(urljoin(url, m.group(2)))
        return f'url("{_data_uri(local)}")' if local else 'url("data:,")'

    text = _CSS_URL.sub(asset, _CSS_IMPORT.sub(nested, text))
    return re.sub(r'</(?=style)', r'<\\/', text, flags=re.I)


def _attr(tag, name):
    m = re.search(rf'\b{name}\s*=\s*(["\'])(.*?)\1', tag, re.I | re.S)
    return m.group(2) if m else ''


def self_contained(html):
    """الصفحة نفسها بلا سكربتات وبلا أي ملف خارجي."""
    html = re.sub(r'<script\b.*?</script\s*>', '', html, flags=re.I | re.S)

    def link(m):
        if 'stylesheet' not in _attr(m.group(0), 'rel').lower():
            return ''
        url = _attr(m.group(0), 'href')
        path = _local_file(url)
        if not path:
            return ''
        css = _css(url.split('?')[0], path, os.path.getmtime(path))
        media = _attr(m.group(0), 'media')
        return f'<style{" media=" + chr(34) + media + chr(34) if media else ""}>{css}</style>'

    def img(m):
        path = _local_file(_attr(m.group(0), 'src'))
        if not path:
            return m.group(0)
        return re.sub(r'\bsrc\s*=\s*(["\']).*?\1', lambda _: f'src="{_data_uri(path)}"', m.group(0), count=1, flags=re.I | re.S)

    html = re.sub(r'<link\b[^>]*>', link, html, flags=re.I)
    html = re.sub(r'<img\b[^>]*>', img, html, flags=re.I)
    meta = f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
    return re.sub(r'(<head\b[^>]*>)', lambda m: m.group(1) + meta, html, count=1, flags=re.I)


# ── التشغيل ───────────────────────────────────────────────────────────────

class _Slot:
    """يحد عدد المتصفحات العاملة معاً بين كل عمليات السيرفر (قفل ملفات)."""

    def __enter__(self):
        self.fh = None
        try:
            import fcntl
        except ImportError:     # ويندوز: جهاز محلي بعدد مستخدمين قليل
            return self
        uid = os.getuid()
        deadline = time.monotonic() + SLOT_WAIT
        while True:
            for i in range(MAX_PARALLEL):
                fh = open(os.path.join(tempfile.gettempdir(), f'enjaz-pdf-{uid}-{i}.lock'), 'w')
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.fh = fh
                    return self
                except OSError:
                    fh.close()
            if time.monotonic() > deadline:
                raise PdfError('النظام مشغول بتجهيز ملفات أخرى، يرجى المحاولة بعد لحظات')
            time.sleep(0.15)

    def __exit__(self, *exc):
        if self.fh:
            self.fh.close()


def _run_browser(command, tmp):
    """
    يشغّل المتصفح ويعيد (كود الخروج، الأخطاء). المتصفح يفتح عمليات فرعية: عند انتهاء المهلة تُنهى كلها،
    والأخطاء تُكتب في ملف لا في أنبوب، وإلا انتظر ويندوز إلى ما لا نهاية عملية فرعية ما زالت تمسك الأنبوب.
    """
    log = Path(tmp, 'browser.log')
    with open(log, 'wb') as errors:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
                                   start_new_session=os.name != 'nt',
                                   env={**os.environ, 'HOME': tmp, 'PATH': SYSTEM_PATH})
        try:
            process.wait(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            _kill_tree(process)
            raise
    return process.returncode, log.read_bytes()


def _kill_tree(process):
    try:
        if os.name == 'nt':
            subprocess.run(['taskkill', '/F', '/T', '/PID', str(process.pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):
        process.kill()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        logger.error('PDF: browser did not stop after kill')


_working = {}   # آخر طريقة نجحت على هذا الجهاز، تُجرَّب أولاً في المرة القادمة


def _attempts():
    """
    طرق التشغيل بالترتيب: (المتصفح، خيارات إضافية). على لينكس طريقة واحدة.
    على ويندوز يعمل النظام كخدمة بحساب SYSTEM، وفيه قد يخرج المتصفح دون ملف: إما لأنه يعيد تشغيل نفسه بحساب أقل
    (do-not-de-elevate) أو لأن العزل لا يعمل داخل الخدمات (no-sandbox، بلاغ Chromium رقم 343750873).
    التشغيل بلا عزل هو الخيار الثاني فقط، والصفحة أصلاً من قوالبنا بلا سكربتات ولا اتصال (self_contained).
    """
    if os.name != 'nt':
        browser = browser_path()
        return [(browser, ())] if browser else []
    options = [(browser, ('--do-not-de-elevate',) + extra) for browser in browser_paths() for extra in ((), ('--no-sandbox',))]
    return sorted(options, key=lambda option: option != _working.get('option'))


def _wait_for_file(target, seconds):
    """الملف المكتمل أو b''. على ويندوز قد يخرج المتصفح قبل اكتمال كتابة الملف."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            data = target.read_bytes()
        except OSError:
            data = b''
        if data.startswith(b'%PDF') and b'%%EOF' in data[-1024:]:
            return data
        if time.monotonic() >= deadline:
            return b''
        time.sleep(0.1)


def _failure_message():
    if os.name == 'nt' and not any(path.lower().endswith('chrome.exe') for path in browser_paths()):
        return ('حفظ PDF يحتاج متصفح Google Chrome على الجهاز الرئيسي الذي يعمل عليه النظام. '
                'ثبّته ثم أعد المحاولة، أو استخدم زر الطباعة')
    return 'تعذر تجهيز الملف، يرجى المحاولة مرة أخرى'


def html_to_pdf(html):
    """يعيد محتوى ملف PDF. يرفع PdfError إن تعذر."""
    attempts = _attempts()
    if not attempts:
        logger.error('PDF: no Chrome/Edge browser found on this machine')
        raise PdfError(_failure_message() if os.name == 'nt' else 'حفظ الملف غير متاح حالياً، يمكن استخدام زر الطباعة')
    page = self_contained(html)
    with _Slot():
        for browser, extra in attempts:
            with tempfile.TemporaryDirectory(prefix='enjaz-pdf-', ignore_cleanup_errors=True) as tmp:
                source, target = Path(tmp, 'page.html'), Path(tmp, 'page.pdf')
                source.write_text(page, encoding='utf-8')
                command = [
                    browser, '--headless', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
                    '--disable-extensions', '--disable-background-networking', '--disable-sync', '--disable-dev-shm-usage',
                    '--host-resolver-rules=MAP * ~NOTFOUND', f'--user-data-dir={Path(tmp, "profile")}', *extra,
                    '--no-pdf-header-footer', f'--print-to-pdf={target}', source.as_uri(),
                ]
                name = ' '.join((os.path.basename(browser),) + extra)
                try:
                    code, errors = _run_browser(command, tmp)
                except (subprocess.TimeoutExpired, OSError) as exc:
                    logger.error('PDF: browser failed (%s): %s', name, type(exc).__name__)
                    continue
                data = _wait_for_file(target, 3 if os.name == 'nt' else 0)
                if data:
                    if os.name == 'nt' and _working.get('option') != (browser, extra):
                        _working['option'] = (browser, extra)
                        logger.warning('PDF: using %s', name)
                    return data
                logger.error('PDF: no output (%s, exit %s): %s', name, code, errors[-500:].decode(errors='ignore'))
    raise PdfError(_failure_message())


def safe_filename(name):
    """اسم ملف صالح في كل الأنظمة، بالعربية."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f\u200e\u200f\u202a-\u202e]+', '-', str(name))
    return re.sub(r'\s+', ' ', name).strip(' .-')[:120] or 'document'


def pdf_response(data, filename):
    name = safe_filename(filename) + '.pdf'
    ascii_name = (re.sub(r'[^A-Za-z0-9._]+', '-', name[:-4]).strip('-.') or 'document') + '.pdf'
    response = HttpResponse(data, content_type='application/pdf')
    response['Content-Disposition'] = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"
    response['Cache-Control'] = 'private, no-store'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


# ── صفحات النظام المطبوعة (التقارير وغيرها) ──────────────────────────────

PAGE_PARAM = '_pdf'
PUBLIC_PAGE_LIMIT = 20      # ملف لكل عنوان في الساعة لغير المسجلين (قائمة أسعار المتجر)


def print_date():
    """تاريخ ترويسة التقارير كما يكتبه المتصفح عند الطباعة: ٣٠ ديسمبر ٢٠٢٦."""
    from django.utils import timezone
    from django.utils.formats import date_format
    text = date_format(timezone.localdate(), 'j F Y')
    return text.translate(str.maketrans('0123456789', '٠١٢٣٤٥٦٧٨٩'))


def page_pdf_name(html):
    from django.utils import timezone
    from django.utils.html import strip_tags
    from html import unescape
    named = re.search(r'\bdata-pdf-name="([^"]+)"', html)
    if named:
        return unescape(named.group(1))
    heading = re.search(r'<h1\b[^>]*>(.*?)</h1>', html, re.S)
    title = ' '.join(unescape(strip_tags(heading.group(1))).split()) if heading else ''
    return f'{title or "تقرير"} - {timezone.localdate():%Y-%m-%d}'


class PagePdfMiddleware:
    """
    ?_pdf=1 على أي صفحة فيها زر «حفظ PDF» (data-pdf-url="self") يعيد الصفحة نفسها ملف PDF.
    الصفحة تمر بالـ view المعتاد أولاً، فتسري عليها الصلاحيات وعزل الفروع والفلاتر كما هي.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.method != 'GET' or request.GET.get(PAGE_PARAM) != '1' or response.status_code != 200 \
                or response.streaming or 'text/html' not in response.get('Content-Type', ''):
            return response
        html = response.content.decode(response.charset)
        if 'data-pdf-url="self"' not in html:
            return response
        from apps.core import ratelimit
        if not request.user.is_authenticated and not ratelimit.allow_ip(request, 'public-pdf', PUBLIC_PAGE_LIMIT, 3600):
            return _page_error('محاولات كثيرة، يرجى المحاولة بعد قليل', 429)
        name = page_pdf_name(html)
        html = re.sub(r'<html\b', '<html data-theme="light"', html, count=1)
        html = re.sub(r'(class="[^"]*\bprintable-scene\b[^"]*")', lambda m: f'{m.group(1)} data-print-date="{print_date()}"',
                      html, count=1)
        try:
            return pdf_response(html_to_pdf(html), name)
        except PdfError as exc:
            return _page_error(str(exc), 503)


def _page_error(message, status):
    from django.http import JsonResponse
    return JsonResponse({'success': False, 'message': message}, status=status, json_dumps_params={'ensure_ascii': False})
