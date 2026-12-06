"""Enjaz Comprehensive Test — one object of every model that a <int:> route fetches, in tenant A AND tenant B, so the isolation
test runs on REAL objects (a 404 on a dummy id proves nothing). Generic factory from the model definition:
required fields are filled (tenant FK -> the tenant, other FKs -> an object of the same tenant, choices -> first).
These rows bypass business rules on purpose: they are only fetched, never used for money/stock checks.

Run from /tmp/<x>_kt/src: PYTHONPATH=/tmp/<x>_kt:/tmp/kt_qa .env/bin/python /tmp/kt_qa/s01_objects.py
"""
import datetime
import json
import os
import uuid
from decimal import Decimal

from kt_common import IDS, ROOT
from django.db import IntegrityError, models, transaction
from django.utils import timezone
from route_models import resolve_all
from apps.core.models import Tenant

TEN = {'A': Tenant.objects.get(pk=IDS['A']), 'B': Tenant.objects.get(pk=IDS['B'])}
# every capability ON for both test tenants, so routes gated by require_capability are really reached
from apps.core.models import TenantCapabilities  # noqa: E402
for t in TEN.values():
    cap = TenantCapabilities.objects.filter(tenant=t).first() or TenantCapabilities.from_business_type(t)
    for f in TenantCapabilities._meta.fields:
        if isinstance(f, models.BooleanField):
            setattr(cap, f.name, True)
    cap.save()
made, failed = {}, {}


def tenant_field(m):
    return next((f for f in m._meta.fields if isinstance(f, models.ForeignKey) and f.related_model is Tenant), None)


def obj_for(m, t, depth=0):
    tf = tenant_field(m)
    qs = m.objects.filter(**{tf.name: t}) if tf else m.objects.all()
    o = qs.order_by('-pk').first()
    return o or create(m, t, depth + 1)


def value(f, t, depth):
    if f.choices:
        return f.choices[0][0]
    if isinstance(f, models.ForeignKey):
        if f.related_model is Tenant:
            return t
        if f.related_model._meta.label == 'accounts.User':
            return t.users.filter(is_tenant_admin=True).first() if hasattr(t, 'users') else None
        return obj_for(f.related_model, t, depth)
    if isinstance(f, (models.DecimalField, models.FloatField)):
        return Decimal('1')
    if isinstance(f, (models.IntegerField, models.BigIntegerField, models.PositiveIntegerField,
                      models.PositiveSmallIntegerField, models.SmallIntegerField)):
        return 1
    if isinstance(f, models.BooleanField):
        return False
    if isinstance(f, models.DateTimeField):
        return timezone.now()
    if isinstance(f, models.DateField):
        return datetime.date(2026, 12, 5)
    if isinstance(f, models.UUIDField):
        return uuid.uuid4()
    if isinstance(f, models.EmailField):
        return 'kt@kt.test'
    if isinstance(f, (models.CharField, models.TextField, models.SlugField)):
        n = f'KT-{t.pk}-{uuid.uuid4().hex[:6]}'
        return n[:f.max_length] if f.max_length else n
    if isinstance(f, models.JSONField):
        return {}
    return None


def create(m, t, depth=0):
    if depth > 4:
        return None
    kw = {}
    for f in m._meta.fields:
        if f.primary_key or f.auto_created or getattr(f, 'auto_now', False) or getattr(f, 'auto_now_add', False):
            continue
        if f.has_default() and not isinstance(f, models.ForeignKey):
            continue
        if (f.null or f.blank) and not (isinstance(f, models.ForeignKey) and f.related_model is Tenant):
            continue
        v = value(f, t, depth)
        if v is None and not f.null:
            return None
        kw[f.name] = v
    try:
        with transaction.atomic():
            o = m.objects.create(**kw)
        return o
    except Exception as e:  # noqa: BLE001
        failed[m._meta.label] = f'{type(e).__name__}: {str(e)[:120]}'
        return None


for p, cb, m in resolve_all():
    if m is None or not tenant_field(m):
        continue
    for key, t in TEN.items():
        o = m.objects.filter(**{tenant_field(m).name: t}).order_by('pk').first() or create(m, t)
        if o:
            made.setdefault(m._meta.label, {})[key] = o.pk
json.dump(made, open(os.path.join(ROOT, 'out', 'objects.json'), 'w'), indent=1)
print(f'models with objects in A and B: {sum(1 for v in made.values() if len(v) == 2)} · failed: {len(failed)}')
for k, v in failed.items():
    print('  FAILED', k, v)
