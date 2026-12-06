"""Enjaz Comprehensive Test — 3.6 uploads: hostile files as an item image (normal item form, and in pms the catalog route that assigns
request.FILES directly). Checks what is stored (name/extension/content) and how it would be served.
Run like ops.py. Multipart is built by hand (http_driver posts urlencoded only)."""
import os
import sys
import urllib.error
import urllib.request
import uuid

from kt_common import IDS, U, summary, verdict
from django.conf import settings
from apps.items.models import Item

BASE = sys.argv[1]
A = IDS['A']
own = U(BASE, 'a_owner')
PNG = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00'
       b'\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82')
import io as _io
from PIL import Image as _Image
_b = _io.BytesIO(); _Image.new('RGB', (4, 4), (200, 30, 30)).save(_b, 'PNG'); PNG = _b.getvalue()
FILES = {
    'html-as-jpg': ('photo.jpg', b'<html><script>alert(document.domain)</script></html>', 'image/jpeg'),
    'svg-script': ('logo.svg', b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', 'image/svg+xml'),
    'html': ('page.html', b'<script>alert(1)</script>', 'text/html'),
    'png+html polyglot named .html': ('x.html', PNG + b'<script>alert(1)</script>', 'image/png'),
    'valid png': ('ok.png', PNG, 'image/png'),
}


def multipart(path, fields, fname, content, ctype):
    b = uuid.uuid4().hex
    parts = []
    for k, v in dict(fields, csrfmiddlewaretoken=own.w.cookie('csrftoken')).items():
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{b}\r\nContent-Disposition: form-data; name="image"; filename="{fname}"\r\nContent-Type: {ctype}\r\n\r\n'.encode()
                 + content + b'\r\n')
    body = b''.join(parts) + f'--{b}--\r\n'.encode()
    req = urllib.request.Request(BASE + path, body, {'Content-Type': f'multipart/form-data; boundary={b}', 'Referer': BASE + '/',
                                                     'X-Requested-With': 'XMLHttpRequest', 'X-CSRFToken': own.w.cookie('csrftoken')})
    try:
        r = own.w.op.open(req, timeout=60)
    except urllib.error.HTTPError as e:
        r = e
    return r.getcode(), r.read().decode('utf-8', 'replace')


def stored(name):
    it = Item.objects.filter(tenant_id=A, name=name).order_by('-pk').first()
    return it, (it.image.name if it and it.image else '')


ROUTES = [('/items/api/create/', {'item_type': 'product', 'cost_price': '1', 'selling_price': '2', 'is_sellable': 'on'})]
if os.path.isdir(os.path.join(settings.BASE_DIR, 'apps', 'catalog')):
    from apps.catalog.models import MasterDrug
    ROUTES.append(('/items/catalog/create/', {'cost_price': '1', 'selling_price': '2', 'is_sellable': 'on'}))


def new_drug():
    from apps.catalog.models import MasterDrug
    u = uuid.uuid4().hex[:8]
    return MasterDrug.objects.create(**{f.name: f'KT{u}' for f in MasterDrug._meta.fields
                                        if f.get_internal_type() == 'CharField' and not f.blank and not f.has_default()}).pk

for path, fields in ROUTES:
    for label, (fname, content, ctype) in FILES.items():
        name = f'KT upload {label} {path} {uuid.uuid4().hex[:4]}'[:120]
        extra = {'master_drug_id': new_drug(), 'barcode': uuid.uuid4().hex[:12]} if 'catalog' in path else {}
        code, txt = multipart(path, dict(fields, name=name, **extra), fname, content, ctype)
        it, img = stored(name)
        ext = os.path.splitext(img)[1].lower()
        if label == 'valid png':
            verdict(bool(img), f'3.6 control: a real PNG is accepted on {path}', f'{code} stored={img}')
            continue
        bad = bool(img) and ext in ('.html', '.htm', '.svg', '.jpg', '.jpeg') and (
            b'<script' in open(os.path.join(settings.MEDIA_ROOT, img), 'rb').read())
        verdict(not bad, f'3.6 {label} refused as an image on {path}', f'{code} {txt[:90]!r} stored={img or "-"}')
summary('uploads')
