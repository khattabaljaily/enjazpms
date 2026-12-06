"""Enjaz Comprehensive Test — map every <int:> route to the model its view fetches (read from the view source), and say whether
tenant A already has an object of it. Used by cross_tenant.py. Run like the other scripts; prints a table."""
import inspect
import re

from kt_common import IDS
from django.apps import apps
from django.urls import URLPattern, URLResolver, get_resolver

SKIP = ('DDQR9KHA/', 'static/', 'media/')
GET404 = re.compile(r'get_object_or_404\(\s*([A-Z]\w*)')
OBJGET = re.compile(r'\b([A-Z]\w*)\.objects(?:\.for_tenant\([^)]*\))?(?:\.\w+\([^)]*\))*?\.get\(')


def model_by_name(name):
    hits = [m for m in apps.get_models() if m.__name__ == name]
    return hits[0] if len(hits) == 1 else None


def unwrap(cb):
    f = cb
    while getattr(f, '__wrapped__', None):
        f = f.__wrapped__
    return f


def int_routes():
    out = []

    def walk(res, prefix):
        for e in res.url_patterns:
            p = prefix + str(e.pattern)
            if isinstance(e, URLResolver):
                walk(e, p)
            elif isinstance(e, URLPattern) and '<int:' in p and not p.startswith(SKIP):
                out.append((p, e.callback))
    walk(get_resolver(), '')
    return out


def resolve_all():
    res = []
    for p, cb in int_routes():
        try:
            src = inspect.getsource(unwrap(cb))
        except (OSError, TypeError):
            src = ''
        names = GET404.findall(src) + OBJGET.findall(src)
        model = next((model_by_name(n) for n in names if model_by_name(n)), None)
        res.append((p, cb, model))
    return res


if __name__ == '__main__':
    A = IDS['A']
    rows = resolve_all()
    have, missing, unknown = 0, {}, 0
    for p, cb, m in rows:
        if m is None:
            unknown += 1
            continue
        f = 'tenant_id' if any(fl.name == 'tenant' for fl in m._meta.fields) else None
        n = m.objects.filter(**{f: A}).count() if f else m.objects.count()
        if n:
            have += 1
        else:
            missing.setdefault(m._meta.label, []).append(p)
    print(f'int routes: {len(rows)} · model found: {len(rows) - unknown} · A has an object: {have} · unknown model: {unknown}')
    for k, v in sorted(missing.items(), key=lambda x: -len(x[1])):
        print(f'  missing {k}: {len(v)} routes')
