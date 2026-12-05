"""
Views للحسابات - التسجيل وتسجيل الدخول
"""
from apps.core.errors import public_error  # رسائل خطأ بلا نص تقني (KT-11)
import json

import logging
from apps.core.utils import dt_ordering
from django.shortcuts import render, redirect, get_object_or_404
from django.http import JsonResponse
from django.contrib.auth import login, logout, authenticate
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.contrib.messages import get_messages
from django.contrib.auth.tokens import default_token_generator
from django.contrib.auth.views import PasswordResetConfirmView
from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from django.utils.encoding import force_bytes, force_str
from .decorators import require_head_office_scoped_permission, require_permission
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.views.decorators.http import require_POST
from datetime import datetime, timedelta
from django.utils import timezone as _tz

from apps.core.models import Tenant, Settings
from .models import UserActivity
from .activity_service import log_activity
from apps.circulars.services import publish_changes, publish_simple, snap, discount_threshold
from apps.core.constants import COUNTRY_TIMEZONE_MAP, COUNTRY_CURRENCY_MAP, TIMEZONE_CURRENCY_MAP, CURRENCY_AR, DEFAULT_COUNTRY, get_timezone_for_country
from .models import PermissionGroup, User
from .forms import Step1UserForm, Step2BusinessForm, Step3SettingsForm, RegistrationRequestForm, LoginForm, UserManagementForm, PasswordResetForm, SetPasswordForm
from .permissions import (
    get_permission_keys, filter_schema_for_tenant,
    get_branch_supervisor_permission_keys, get_enterprise_owner_permission_keys,
    branch_supervisor_excluded_categories, enterprise_owner_excluded_categories, get_scope_excluded_permission_keys,
)


def _wants_json(request):
    return (
        getattr(request, 'is_api', False)
        or request.headers.get('x-requested-with') == 'XMLHttpRequest'
    )


def _serialize_form_errors(form):
    return {field: [str(error) for error in errors] for field, errors in form.errors.items()}


def _first_error_message(errors_dict, default='يرجى التحقق من الحقول المطلوبة'):
    if '__all__' in errors_dict and errors_dict['__all__']:
        return errors_dict['__all__'][0]

    for _, messages_list in errors_dict.items():
        if messages_list:
            return messages_list[0]
    return default


def _ensure_tenant(request):
    tenant = getattr(request, 'tenant', None)
    if not tenant:
        return None
    return tenant


def _json_error(message, status=400):
    return JsonResponse({'success': False, 'message': message}, status=status, json_dumps_params={'ensure_ascii': False})


def _clear_messages(request):
    """Clear any pending Django messages from the session."""
    storage = get_messages(request)
    for _ in storage:
        pass


def _json_ok(data=None, msg='تمت العملية بنجاح'):
    payload = {'success': True, 'message': msg}
    if data is not None:
        payload['data'] = data
    return JsonResponse(payload, json_dumps_params={'ensure_ascii': False})


def _manageable_users(request, tenant):
    """
    المستخدمون الذين يجوز للمستخدم الحالي إدارتهم من شاشة المستخدمين.
    مستخدم مربوط بفرع (مدير الفرع): موظفو فرعه فقط — لا مستخدمو الفروع الأخرى
    ولا مدير النشاط. بلا فرع (نسخ غير المؤسسات): كل مستخدمي النشاط كالمعتاد.
    """
    qs = User.objects.for_tenant(tenant)
    if _is_head_office(request):
        # نطاق إدارة النشاط: موظفو الإدارة بلا فرع فقط — لا مدير النشاط ولا موظفي الفروع.
        return qs.filter(branch__isnull=True, is_tenant_admin=False, is_superuser=False)
    branch = getattr(request, 'branch', None)
    if branch is not None:
        qs = qs.filter(branch=branch, is_tenant_admin=False, is_superuser=False)
    return qs


def _is_head_office(request):
    """True لو نفّذ require_head_office_scoped_permission نطاق إدارة النشاط لهذا الطلب."""
    return bool(getattr(request, 'head_office_scope', False))


def _user_form(request, tenant, *args, **kwargs):
    return UserManagementForm(*args, tenant=tenant, forced_branch=getattr(request, 'branch', None),
                              head_office=_is_head_office(request), **kwargs)


def _users_perm(request, action):
    """صلاحية الإجراء في نطاق الطلب: مستخدمو إدارة النشاط أو المستخدمون المعتادون."""
    return request.user.has_perm_key(f'{action}_admin_users' if _is_head_office(request) else f'{action}_users')


def _branch_protected_user_error(request, target):
    """مستخدم الفرع لا يعدّل/يحذف مشرف الفرع (ولا نفسه) من هذه الشاشة."""
    if getattr(request, 'branch', None) is None:
        return None
    if target.is_branch_supervisor or target.pk == request.user.pk:
        return _json_error('لا يمكنك تعديل مشرف الفرع أو حسابك من هذه الشاشة', status=403)
    return None


@login_required
@require_head_office_scoped_permission('view_users', 'view_admin_users')
def user_list(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')

    qs = _manageable_users(request, tenant)
    total = qs.count()
    active = qs.filter(is_active=True).count()
    inactive = total - active

    # is_owner_group مستبعدة عمداً — راجع apps/accounts/models.py::PermissionGroup.is_owner_group
    form = _user_form(request, tenant)
    groups = form.fields['permission_groups'].queryset.values('id', 'name')

    context = {
        'stats': {
            'total': total,
            'active': active,
            'inactive': inactive,
        },
        'form': form,
        'permission_groups': json.dumps(list(groups), ensure_ascii=False),
        'branch_locked': getattr(request, 'branch', None) is not None or _is_head_office(request),
        'head_office': _is_head_office(request),
        'can': {action: _users_perm(request, action) for action in ('add', 'change', 'delete')},
    }
    return render(request, 'accounts/user_list.html', context)


@login_required
@require_head_office_scoped_permission('view_users', 'view_admin_users')
def user_table_api(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return JsonResponse({'success': False, 'message': 'لا يوجد نشاط تجاري'}, status=400, json_dumps_params={'ensure_ascii': False})

    draw = int(request.GET.get('draw', 1))
    start = int(request.GET.get('start', 0))
    length = int(request.GET.get('length', 25))
    search_value = request.GET.get('search[value]', '').strip()
    status = request.GET.get('status', '').strip()

    queryset = _manageable_users(request, tenant)
    records_total = queryset.count()

    if status == 'active':
        queryset = queryset.filter(is_active=True)
    elif status == 'inactive':
        queryset = queryset.filter(is_active=False)

    if search_value:
        queryset = queryset.filter(
            Q(username__icontains=search_value)
            | Q(email__icontains=search_value)
            | Q(first_name__icontains=search_value)
            | Q(last_name__icontains=search_value)
        )

    records_filtered = queryset.count()

    order_column_index = request.GET.get('order[0][column]', '0')
    order_dir = request.GET.get('order[0][dir]', 'asc')
    order_column_name = request.GET.get(f'columns[{order_column_index}][data]', 'date_joined')

    allowed_order_fields = {
        'username': 'username',
        'full_name': 'first_name',
        'email': 'email',
        'is_active': 'is_active',
        'date_joined': 'date_joined',
    }
    order_field = allowed_order_fields.get(order_column_name, 'date_joined')
    if order_dir == 'desc':
        order_field = f'-{order_field}'

    queryset = queryset.order_by(*dt_ordering(request, order_field))[start:start + length]

    data = [
        {
            'id': user.id,
            'username': user.username,
            'full_name': user.get_full_name(),
            'email': user.email or '-',
            'is_active': user.is_active,
            'date_joined': user.date_joined.strftime('%Y-%m-%d'),
        }
        for user in queryset
    ]

    return JsonResponse({
        'draw': draw,
        'recordsTotal': records_total,
        'recordsFiltered': records_filtered,
        'data': data,
        'perms': {
            'edit': _users_perm(request, 'change'),
            'delete': _users_perm(request, 'delete'),
        },
    }, json_dumps_params={'ensure_ascii': False})


def _active_users_count(tenant):
    """عدد المستخدمين المحسوبين ضمن حد الباقة: النشطون فقط."""
    return User.objects.filter(tenant=tenant, is_active=True).count()


@login_required
@require_head_office_scoped_permission('add_users', 'add_admin_users')
def user_create_api(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return _json_error('لا يوجد نشاط تجاري')
    if request.method != 'POST':
        return JsonResponse({'success': False, 'message': 'الطريقة غير مسموحة'}, status=405, json_dumps_params={'ensure_ascii': False})
    
    # المستخدمون المعطَّلون لا يُحسبون ضمن حد الباقة، فيمكن إنشاء حساب معطَّل
    # حتى عند بلوغ الحد، ويُفحص الحد عند التفعيل.
    wants_active = request.POST.get('is_active') == 'on'
    if wants_active and _active_users_count(tenant) >= tenant.max_users:
        return JsonResponse(
            {
                'success': False,
                'message': (
                    f'لقد وصلت للحد الأقصى المسموح به من المستخدمين ({tenant.max_users}). '
                    'يرجى ترقية الباقة لزيادة الحد.'
                ),
            },
            status=403,
            json_dumps_params={'ensure_ascii': False}
        )

    form = _user_form(request, tenant, request.POST)
    if not form.is_valid():
        return JsonResponse({
            'success': False,
            'message': 'يرجى التحقق من الحقول المطلوبة',
            'errors': _serialize_form_errors(form),
        }, status=400, json_dumps_params={'ensure_ascii': False})

    user = form.save()
    log_activity(request, 'إضافة مستخدم جديد',
                 f"المستخدم: {user.get_full_name()}\nاسم الدخول: {user.username}", 'create')
    publish_simple(request, 'user.create', 'أضاف مستخدماً جديداً', user.username,
                   extra='مدير نشاط' if user.is_tenant_admin else '')

    return _json_ok({'id': user.id}, 'تم إضافة المستخدم بنجاح')


@login_required
@require_head_office_scoped_permission('view_users', 'view_admin_users')
def user_detail_api(request, pk):
    tenant = _ensure_tenant(request)
    if not tenant:
        return _json_error('لا يوجد نشاط تجاري')

    user = get_object_or_404(_manageable_users(request, tenant), pk=pk)
    
    active_groups = [group.id for group in user.permission_groups.filter(is_active=True)]
    
    return _json_ok({
        'id': user.id,
        'username': user.username,
        'first_name': user.first_name,
        'last_name': user.last_name,
        'email': user.email,
        'phone': getattr(user, 'phone', ''),
        'branch': user.branch_id,
        'is_tenant_admin': getattr(user, 'is_tenant_admin', False),
        'is_branch_supervisor': getattr(user, 'is_branch_supervisor', False),
        'is_active': user.is_active,
        'permission_groups': active_groups,
        'is_agent_user': hasattr(user, 'agent_profile'),
    })


@login_required
@require_head_office_scoped_permission('change_users', 'change_admin_users')
def user_update_api(request, pk):
    tenant = _ensure_tenant(request)
    if not tenant:
        return _json_error('لا يوجد نشاط تجاري')
    if request.method != 'POST':
        return JsonResponse({'success': False, 'message': 'الطريقة غير مسموحة'}, status=405, json_dumps_params={'ensure_ascii': False})

    user = get_object_or_404(_manageable_users(request, tenant), pk=pk)
    protected = _branch_protected_user_error(request, user)
    if protected:
        return protected

    if (not user.is_active and request.POST.get('is_active') == 'on'
            and _active_users_count(tenant) >= tenant.max_users):
        return _json_error(
            f'لا يمكن تفعيل المستخدم: وصلت للحد الأقصى من المستخدمين النشطين ({tenant.max_users}). '
            'عطّل مستخدماً آخر أو رقِّ الباقة.', status=403)

    user_labels = {'is_active': 'نشط', 'is_tenant_admin': 'مدير نشاط', 'is_branch_supervisor': 'مشرف فرع',
                   'branch': 'الفرع'}
    user_before = snap(user, user_labels)
    groups_before = sorted(user.permission_groups.values_list('name', flat=True))
    form = _user_form(request, tenant, request.POST, instance=user)
    if not form.is_valid():
        return JsonResponse({
            'success': False,
            'message': 'يرجى التحقق من الحقول المطلوبة',
            'errors': _serialize_form_errors(form),
        }, status=400, json_dumps_params={'ensure_ascii': False})
    
    user_obj = form.save()
    groups_after = sorted(user_obj.permission_groups.values_list('name', flat=True))
    if groups_before != groups_after:
        user_labels['_groups'] = 'مجموعات الصلاحيات'
        user_before['_groups'] = '، '.join(groups_before) or '—'
        user_obj._groups = '، '.join(groups_after) or '—'
    publish_changes(request, 'user.update', user_obj, user_before, user_labels, 'المستخدم')
    
    return _json_ok(None, 'تم تحديث بيانات المستخدم بنجاح')


@login_required
@require_head_office_scoped_permission('delete_users', 'delete_admin_users')
def user_delete_api(request, pk):
    tenant = _ensure_tenant(request)
    if not tenant:
        return _json_error('لا يوجد نشاط تجاري')
    if request.method != 'POST':
        return JsonResponse({'success': False, 'message': 'الطريقة غير مسموحة'}, status=405, json_dumps_params={'ensure_ascii': False})

    if request.user.pk == pk:
        return _json_error('لا يمكن حذف المستخدم الحالي')

    user = get_object_or_404(_manageable_users(request, tenant), pk=pk)
    protected = _branch_protected_user_error(request, user)
    if protected:
        return protected
    if hasattr(user, 'agent_profile'):
        return _json_error('لا يمكن حذف هذا المستخدم لأنه مرتبط بمندوب. احذف المندوب أولاً أو افصل الحساب منه.')
    deleted_username = user.username
    user.delete()
    publish_simple(request, 'user.delete', 'حذف المستخدم', deleted_username)
    return _json_ok(None, 'تم حذف المستخدم بنجاح')


def _manageable_groups(tenant):
    """
    مجموعات الصلاحيات التي تُعرض وتُدار من شاشة "المجموعات والصلاحيات": تُستبعد
    مجموعة "مدير النشاط" التلقائية (is_owner_group) — هي ملف صلاحيات صاحب
    الاشتراك نفسه، فلا تُعرض ولا تُعدَّل ولا تُحذف ولا تُمنح لأحد من هنا.
    """
    return PermissionGroup.objects.filter(tenant=tenant, is_owner_group=False)


@login_required
@require_permission('view_permissiongroups')
def permission_group_list(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')

    # تمرير المستخدمين والمجموعات إلى الـ template
    users = User.objects.for_tenant(tenant).filter(is_active=True).values('id', 'username', 'first_name', 'last_name')

    schema = filter_schema_for_tenant(tenant)
    central = tenant.is_central_purchasing()

    return render(request, 'accounts/permission_group_list.html', {
        'permission_schema': json.dumps(schema, ensure_ascii=False),
        'users': json.dumps(list(users), ensure_ascii=False),
        'is_enterprise_tenant': tenant.is_enterprise(),
        'group_scope_excluded': json.dumps({
            'branch': sorted(branch_supervisor_excluded_categories(central)),
            'admin': sorted(enterprise_owner_excluded_categories(central)),
        }, ensure_ascii=False),
        # مفاتيح موسومة بنطاق مستبعد داخل أقسام مشتركة (مثل تقارير تفاصيل الفرع).
        'group_scope_excluded_keys': json.dumps({
            'branch': get_scope_excluded_permission_keys('admin_only', central),
            'admin': get_scope_excluded_permission_keys('branch_ops', central),
        }),
    })


@login_required
@require_permission('view_permissiongroups')
def permission_group_table_api(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return _json_error('لا يوجد نشاط تجاري')

    draw = int(request.GET.get('draw', 1))
    start = int(request.GET.get('start', 0))
    length = int(request.GET.get('length', 25))
    search_value = request.GET.get('search[value]', '').strip()

    queryset = _manageable_groups(tenant)
    total = queryset.count()

    if search_value:
        queryset = queryset.filter(name__icontains=search_value)

    filtered = queryset.count()
    groups = queryset.order_by('-id')[start:start + length]

    data = [
        {
            'id': group.id,
            'name': group.name,
            'description': group.description or '—',
            'member_count': group.users.count(),
            'permission_count': len(group.get_permission_keys()),
            'is_active': group.is_active,
            'scope': group.scope,
        }
        for group in groups
    ]

    return JsonResponse({
        'draw': draw,
        'recordsTotal': total,
        'recordsFiltered': filtered,
        'data': data,
    }, json_dumps_params={'ensure_ascii': False})


@login_required
@require_permission('view_permissiongroups')
def permission_group_schema_api(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return _json_error('لا يوجد نشاط تجاري')
    return _json_ok(filter_schema_for_tenant(tenant))


@login_required
@require_permission('view_permissiongroups')
def permission_group_detail_api(request, pk):
    tenant = _ensure_tenant(request)
    if not tenant:
        return _json_error('لا يوجد نشاط تجاري')

    group = get_object_or_404(_manageable_groups(tenant), pk=pk)
    return _json_ok({
        'id': group.id,
        'name': group.name,
        'description': group.description,
        'is_active': group.is_active,
        'permissions': group.permissions,
        'users': [user.id for user in group.users.filter(is_active=True)],
        'scope': group.scope,
    })


def _valid_keys_for_scope(tenant, scope):
    """
    مفاتيح الصلاحيات المسموح حفظها في مجموعة صلاحيات، حسب نطاقها. نطاق
    'branch'/'admin' لا يُنفَّذ إلا لنسخة المؤسسات — يعكس تماماً نفس
    الفلترة المطبّقة تلقائياً على مشرف الفرع/مدير النشاط (راجع
    apps/accounts/permissions.py) بدل الثقة بما يُرسله العميل فقط.

    بالإضافة لذلك، نتقاطع دائماً مع filter_schema_for_tenant (نفس الفلترة
    المطبّقة وقت العرض) — بدونها كان بإمكان tenant غير Enterprise حفظ مفتاح
    صلاحية لميزة لا تدعمها باقته/قدراته أصلاً (لا يظهر أصلاً كـ checkbox في
    الواجهة) لو أُرسل يدوياً في الطلب.
    """
    central = tenant.is_central_purchasing()
    if tenant.is_enterprise() and scope == 'branch':
        base_keys = set(get_branch_supervisor_permission_keys(central))
    elif tenant.is_enterprise() and scope == 'admin':
        base_keys = set(get_enterprise_owner_permission_keys(central))
    else:
        base_keys = set(get_permission_keys())

    tenant_schema = filter_schema_for_tenant(tenant)
    tenant_visible_keys = {key for perms in tenant_schema.values() for key in perms}
    return base_keys & tenant_visible_keys


@login_required
@require_permission('add_permissiongroups')
def permission_group_create_api(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return _json_error('لا يوجد نشاط تجاري')
    if request.method != 'POST':
        return _json_error('الطريقة غير مسموحة', status=405)

    name = request.POST.get('name', '').strip()
    description = request.POST.get('description', '').strip()
    permissions_json = request.POST.get('permissions', '{}')
    scope = request.POST.get('scope', '').strip()
    if scope not in dict(PermissionGroup.SCOPE_CHOICES):
        scope = ''

    if not name:
        return _json_error('يرجى إدخال اسم المجموعة')
    if PermissionGroup.objects.filter(tenant=tenant, name=name).exists():
        return _json_error('توجد مجموعة صلاحيات بهذا الاسم بالفعل')
    if tenant.is_enterprise() and not scope:
        return _json_error('يرجى تحديد نطاق المجموعة (فروع أو إدارة النشاط)')

    try:
        permissions = json.loads(permissions_json)
    except ValueError:
        permissions = {}

    valid_keys = _valid_keys_for_scope(tenant, scope)
    # Build complete permissions dict with all valid keys (default to False)
    sanitized_permissions = {
        key: bool(permissions.get(key, False))
        for key in valid_keys
    }

    group = PermissionGroup.objects.create(
        tenant=tenant,
        name=name,
        description=description,
        scope=scope if tenant.is_enterprise() else '',
        permissions=sanitized_permissions,
        is_active=request.POST.get('is_active') == 'on',
    )

    enabled_count = sum(1 for p in sanitized_permissions.values() if p)
    publish_simple(request, 'permission_group.create', 'أنشأ مجموعة صلاحيات', group.name,
                   extra=f'{enabled_count} صلاحية مفعّلة')
    log_activity(request, 'إنشاء مجموعة صلاحيات جديدة',
                 f"المجموعة: {group.name}\nعدد الصلاحيات المفعّلة: {enabled_count}", 'create')
    return _json_ok({
        'id': group.id,
        'saved_permissions': sanitized_permissions,
        'permission_count': enabled_count,
        'total_permissions': len(valid_keys),
    }, 'تم إنشاء المجموعة بنجاح')


@login_required
@require_permission('change_permissiongroups')
def permission_group_update_api(request, pk):
    tenant = _ensure_tenant(request)
    if not tenant:
        return _json_error('لا يوجد نشاط تجاري')
    if request.method != 'POST':
        return _json_error('الطريقة غير مسموحة', status=405)

    group = get_object_or_404(_manageable_groups(tenant), pk=pk)
    name = request.POST.get('name', '').strip()
    description = request.POST.get('description', '').strip()
    permissions_json = request.POST.get('permissions', '{}')
    scope = request.POST.get('scope', group.scope).strip()
    if scope not in dict(PermissionGroup.SCOPE_CHOICES):
        scope = ''

    if not name:
        return _json_error('يرجى إدخال اسم المجموعة')
    if PermissionGroup.objects.filter(tenant=tenant, name=name).exclude(pk=group.pk).exists():
        return _json_error('توجد مجموعة صلاحيات بهذا الاسم بالفعل')

    try:
        permissions = json.loads(permissions_json)
    except ValueError:
        permissions = {}

    valid_keys = _valid_keys_for_scope(tenant, scope)
    # Build complete permissions dict with all valid keys (default to False)
    sanitized_permissions = {
        key: bool(permissions.get(key, False))
        for key in valid_keys
    }

    old_name = group.name
    old_enabled = {k for k, v in (group.permissions or {}).items() if v}
    group.name = name
    group.description = description
    group.scope = scope if tenant.is_enterprise() else ''
    group.permissions = sanitized_permissions
    group.is_active = request.POST.get('is_active') == 'on'
    group.save()
    new_enabled = {k for k, v in sanitized_permissions.items() if v}
    added, removed = sorted(new_enabled - old_enabled), sorted(old_enabled - new_enabled)
    if added or removed or old_name != name:
        bits = []
        if old_name != name:
            bits.append(f'الاسم من «{old_name}» إلى «{name}»')
        if added:
            bits.append('أُضيفت: ' + '، '.join(added[:8]) + (f' و{len(added) - 8} أخرى' if len(added) > 8 else ''))
        if removed:
            bits.append('أُزيلت: ' + '، '.join(removed[:8]) + (f' و{len(removed) - 8} أخرى' if len(removed) > 8 else ''))
        publish_simple(request, 'permission_group.update', 'عدّل مجموعة الصلاحيات', name, extra='؛ '.join(bits),
                       before={'permissions': len(old_enabled)}, after={'permissions': len(new_enabled)})

    # العضوية لا تُعدَّل من هنا: تُسند المجموعات للمستخدم من شاشة إدارة المستخدمين.

    enabled_count = sum(1 for p in sanitized_permissions.values() if p)
    return _json_ok({
        'id': group.id,
        'saved_permissions': sanitized_permissions,
        'permission_count': enabled_count,
        'total_permissions': len(valid_keys),
    }, 'تم تحديث المجموعة بنجاح')


@login_required
@require_permission('delete_permissiongroups')
def permission_group_delete_api(request, pk):
    tenant = _ensure_tenant(request)
    if not tenant:
        return _json_error('لا يوجد نشاط تجاري')
    if request.method != 'POST':
        return _json_error('الطريقة غير مسموحة', status=405)

    group = get_object_or_404(_manageable_groups(tenant), pk=pk)
    group_name = group.name
    group.delete()
    publish_simple(request, 'permission_group.delete', 'حذف مجموعة الصلاحيات', group_name)
    return _json_ok(None, 'تم حذف المجموعة بنجاح')




REGISTRATION_WHATSAPP_NUMBER = '249110100110'
REGISTRATION_REQUEST_RECIPIENT = 'khattabaljaily@gmail.com'


def registration_closed(request):
    """صفحة إيقاف التسجيل الذاتي المؤقت - نموذج طلب تواصل بديل"""
    _clear_messages(request)
    form = RegistrationRequestForm()
    return render(request, 'accounts/registration_closed.html', {
        'form': form,
        'whatsapp_number': REGISTRATION_WHATSAPP_NUMBER,
    })


def registration_request_api(request):
    """استقبال طلب التواصل لإنشاء حساب أثناء إيقاف التسجيل الذاتي"""
    if request.method != 'POST':
        return _json_error('الطريقة غير مسموحة', status=405)

    from apps.core import ratelimit
    ip = ratelimit.client_ip(request)
    k_ip = f'regreq-ip:{ip}'
    if ratelimit.is_limited(k_ip, ratelimit.ip_limit(ip, 3), 3600):   # KT-09: كل طلب يُرسل بريداً إلى الإدارة
        return _json_error('تجاوزت عدد طلبات التواصل المسموح بها. حاول مرة أخرى بعد ساعة.', status=429)

    form = RegistrationRequestForm(request.POST)
    if not form.is_valid():
        errors = _serialize_form_errors(form)
        return JsonResponse({
            'success': False,
            'message': _first_error_message(errors),
            'errors': errors,
        }, status=400, json_dumps_params={'ensure_ascii': False})
    ratelimit.record(k_ip)

    data = form.cleaned_data
    version_label = dict(RegistrationRequestForm.VERSION_CHOICES).get(data['version_type'], data['version_type'])

    from apps.core.branding import get_brand_name
    email_context = {
        'personal_email': data['personal_email'],
        'business_name': data['business_name'],
        'phone': data['phone'],
        'address': data['address'],
        'version_type': version_label,
        'purchasing_mode': (
            dict(RegistrationRequestForm.PURCHASING_CHOICES).get(data.get('purchasing_mode') or 'central', '')
            if data['version_type'] == 'multi_branch' else '—'),
        'hard_currency_mode': 'مفعّل' if data['hard_currency_mode'] else 'غير مفعّل',
        'now': _tz.now(),
        'app_name': get_brand_name(),
    }

    subject = f"طلب إنشاء حساب جديد - {data['business_name']}"
    html_message = render_to_string('accounts/email/registration_request_email.html', email_context)

    try:
        send_mail(
            subject=subject,
            message='',
            html_message=html_message,
            from_email=None,
            recipient_list=[REGISTRATION_REQUEST_RECIPIENT],
            fail_silently=False,
        )
    except Exception:
        pass

    return _json_ok(None, 'تم استلام طلبك بنجاح')


def register_step1(request):
    """الخطوة 1: معلومات المستخدم"""
    from apps.core.models import PlatformSettings
    if not PlatformSettings.get().self_registration_enabled:
        return registration_closed(request)

    _clear_messages(request)
    if request.method == 'POST':
        form = Step1UserForm(request.POST)
        if form.is_valid():
            request.session['reg_step1'] = {
                'username': form.cleaned_data['username'],
                'email': form.cleaned_data['email'],
                'password': form.cleaned_data['password'],
            }

            if _wants_json(request):
                return JsonResponse({
                    'success': True,
                    'message': 'تم حفظ بيانات المستخدم بنجاح',
                    'redirect_url': reverse('accounts:register_step2'),
                }, json_dumps_params={'ensure_ascii': False})

            return redirect('accounts:register_step2')
        if _wants_json(request):
            errors = _serialize_form_errors(form)
            return JsonResponse({
                'success': False,
                'message': _first_error_message(errors),
                'errors': errors,
            }, status=400, json_dumps_params={'ensure_ascii': False})
    else:
        initial = request.session.get('reg_step1', {})
        form = Step1UserForm(initial=initial)

    return render(request, 'accounts/register_step1.html', {
        'form': form,
        'step': 1,
        'total_steps': 3,
    })


def register_step2(request):
    """الخطوة 2: معلومات النشاط التجاري"""
    _clear_messages(request)
    
    # التحقق من إتمام الخطوة 1
    if 'reg_step1' not in request.session:
        if _wants_json(request):
            return JsonResponse({
                'success': False,
                'message': 'يرجى إكمال الخطوة الأولى أولاً',
                'redirect_url': reverse('accounts:register_step1'),
            }, status=400, json_dumps_params={'ensure_ascii': False})
        return redirect('accounts:register_step1')
    
    country_timezone_map_json = json.dumps(COUNTRY_TIMEZONE_MAP, ensure_ascii=False)
    country_currency_map_json = json.dumps(COUNTRY_CURRENCY_MAP, ensure_ascii=False)
    timezone_preview = '—'

    if request.method == 'POST':
        form = Step2BusinessForm(request.POST)
        if form.is_valid():
            country_value = form.cleaned_data['country']
            timezone_value = get_timezone_for_country(country_value)
            # حفظ البيانات في Session
            request.session['reg_step2'] = {
                'business_type_id': form.cleaned_data['business_type'].id,
                'business_name': form.cleaned_data['business_name'],
                'phone': form.cleaned_data['phone'],
                'address': form.cleaned_data['address'],
                'city': form.cleaned_data['city'],
                'country': country_value,
                'timezone': timezone_value,
            }

            if _wants_json(request):
                return JsonResponse({
                    'success': True,
                    'message': 'تم حفظ بيانات النشاط التجاري بنجاح',
                    'redirect_url': reverse('accounts:register_step3'),
                }, json_dumps_params={'ensure_ascii': False})

            return redirect('accounts:register_step3')
        if _wants_json(request):
            errors = _serialize_form_errors(form)
            return JsonResponse({
                'success': False,
                'message': _first_error_message(errors),
                'errors': errors,
            }, status=400, json_dumps_params={'ensure_ascii': False})
        country_posted = request.POST.get('country', '')
        timezone_preview = get_timezone_for_country(country_posted) if country_posted else '—'
    else:
        initial = dict(request.session.get('reg_step2', {}))
        # المفتاح المحفوظ في الجلسة هو business_type_id (يُستخدم لاحقاً في
        # register_step3 لجلب BusinessType)، بينما حقل الفورم اسمه
        # business_type — بدون هذا التحويل، BoundField.value() لا يجد القيمة
        # فيعود دائماً للنوع الافتراضي (Step2BusinessForm.__init__)، فيُفقد
        # اختيار المستخدم بصمت عند العودة للخطوة 2 (رجوع المتصفح أو "السابق").
        if 'business_type_id' in initial:
            initial['business_type'] = initial.pop('business_type_id')
        form = Step2BusinessForm(initial=initial)
        timezone_preview = get_timezone_for_country(initial['country']) if initial.get('country') else '—'

    return render(request, 'accounts/register_step2.html', {
        'form': form,
        'step': 2,
        'total_steps': 3,
        'country_timezone_map_json': country_timezone_map_json,
        'country_currency_map_json': country_currency_map_json,
        'timezone_preview': timezone_preview,
    })


def register_step3(request):
    """الخطوة 3: إعدادات النظام وإنشاء الحساب"""
    _clear_messages(request)
    
    # التحقق من إتمام الخطوات السابقة
    if 'reg_step1' not in request.session or 'reg_step2' not in request.session:
        if _wants_json(request):
            return JsonResponse({
                'success': False,
                'message': 'يرجى إكمال خطوات التسجيل السابقة أولاً',
                'redirect_url': reverse('accounts:register_step1'),
            }, status=400, json_dumps_params={'ensure_ascii': False})
        return redirect('accounts:register_step1')
    
    if request.method == 'POST':
        form = Step3SettingsForm(request.POST)
        if form.is_valid():
            try:
                with transaction.atomic():
                    # استرجاع بيانات الخطوات السابقة
                    step1_data = request.session['reg_step1']
                    step2_data = request.session['reg_step2']
                    
                    # 1. إنشاء Tenant
                    from apps.core.models import BusinessType
                    business_type = BusinessType.objects.get(id=step2_data['business_type_id'])
                    
                    from apps.core.models import PlatformSettings
                    subscription_plan = form.cleaned_data.get('subscription_plan', 'basic')
                    trial_duration = PlatformSettings.get().default_trial_days
                    plan_limits = Tenant.PLAN_LIMITS.get(subscription_plan, Tenant.PLAN_LIMITS['basic'])

                    hard_currency_mode = form.cleaned_data.get('hard_currency_mode', False)
                    tenant = Tenant.objects.create(
                        name=step2_data['business_name'],
                        business_type=business_type,
                        phone=step2_data['phone'],
                        address=step2_data['address'],
                        city=step2_data['city'],
                        subscription_plan=subscription_plan,
                        subscription_start=_tz.localdate(),
                        subscription_expires=_tz.localdate() + timedelta(days=trial_duration),
                        # كل تسجيل ذاتي يبدأ كحساب تجريبي — المشرف يقرر عند
                        # الاعتماد إن كان يبقى تجريبياً أم يتحول لحساب حقيقي.
                        is_demo=True,
                        version_type=form.cleaned_data['version_type'],
                        # نمط المشتريات يُحدَّد الآن مرة واحدة ويُقفل (لا يتغير بعد إنشاء الحساب).
                        purchasing_mode=form.cleaned_data['purchasing_mode'],
                        purchasing_mode_locked=True,
                        # المخازن والفروع وعدد المستخدمين تتحدد من الباقة مباشرة، مو من
                        # إدخال حر بالنموذج — نفس حدود صفحة الأسعار بالضبط.
                        max_stocks=plan_limits['max_stocks'],
                        max_branches=plan_limits['max_branches'],
                        max_users=plan_limits['max_users'],
                        timezone=form.cleaned_data['timezone'],
                        currency=form.cleaned_data['currency'],
                        hard_currency_mode=hard_currency_mode,
                        hard_currency=form.cleaned_data.get('hard_currency', 'USD') if hard_currency_mode else 'USD',
                        exchange_rate=form.cleaned_data.get('exchange_rate') or 1,
                        exchange_rate_updated_at=_tz.now() if hard_currency_mode else None,
                        is_approved=False,
                    )
                    
                    # 2. إنشاء User
                    user = User.objects.create_user(
                        username=step1_data['username'],
                        email=step1_data['email'],
                        password=step1_data['password'],
                        tenant=tenant,
                        is_tenant_admin=True,
                    )

                    # 2.1 إنشاء مجموعة مدير النشاط الافتراضية وتعيين جميع الصلاحيات لها
                    owner_group = PermissionGroup.create_owner_group(tenant, name='مدير النشاط')
                    owner_group.users.add(user)
                    
                    # 3. إنشاء Settings
                    settings = Settings.objects.create(
                        tenant=tenant,
                        tax_enabled=form.cleaned_data['tax_enabled'],
                        tax_value=form.cleaned_data.get('tax_value', 0),
                    )
                    
                    # 4. تسجيل دخول المستخدم تلقائياً (backend صريح: يوجد أكثر من backend في الإعدادات)
                    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
                    
                    # 5. مسح بيانات Session
                    request.session.pop('reg_step1', None)
                    request.session.pop('reg_step2', None)

                    # 6. Send admin notification email
                    try:
                        from django.core.mail import EmailMessage
                        from django.template.loader import render_to_string
                        from django.utils import timezone as tz
                        from django.conf import settings as django_settings
                        from apps.core.branding import get_brand_name
                        html_body = render_to_string('core/email/new_tenant_notification.html', {
                            'tenant': tenant,
                            'admin_full_name': user.get_full_name() or step1_data['username'],
                            'admin_username': step1_data['username'],
                            'admin_email': step1_data.get('email', ''),
                            'created_at': tz.now(),
                            'dashboard_url': request.build_absolute_uri('/tenants/'),
                            'app_name': get_brand_name(),
                        })
                        msg = EmailMessage(
                            subject=f'New Tenant Registered: {tenant.name}',
                            body=html_body,
                            from_email='{} <{}>'.format(get_brand_name(), django_settings.EMAIL_HOST_USER),
                            to=['khattabaljaily@gmail.com'],
                        )
                        msg.content_subtype = 'html'
                        msg.send(fail_silently=False)
                    except Exception as _email_err:
                        import logging
                        logging.getLogger(__name__).error('registration email failed: %s', _email_err, exc_info=True)

                    # 7. Send "pending approval" email to the new tenant admin (backgrounded
                    # so a slow/unreachable SMTP server can never block this request)
                    def _send_pending_email(tenant_id, admin_email, admin_full_name):
                        try:
                            from django.core.mail import EmailMessage
                            from django.template.loader import render_to_string
                            from django.conf import settings as django_settings
                            from apps.core.branding import get_brand_name
                            tenant_obj = Tenant.objects.get(pk=tenant_id)
                            html_body = render_to_string('accounts/email/trial_pending_email.html', {
                                'tenant': tenant_obj,
                                'admin_full_name': admin_full_name,
                                'app_name': get_brand_name(),
                            })
                            msg = EmailMessage(
                                subject=f'طلبك قيد المراجعة - {tenant_obj.name}',
                                body=html_body,
                                from_email='{} <{}>'.format(get_brand_name(), django_settings.EMAIL_HOST_USER),
                                to=[admin_email],
                            )
                            msg.content_subtype = 'html'
                            if admin_email:
                                msg.send(fail_silently=False)
                        except Exception as _e:
                            import logging
                            logging.getLogger(__name__).error('pending approval email failed: %s', _e, exc_info=True)

                    import threading
                    _pending_email_args = (tenant.id, user.email, user.get_full_name() or step1_data['username'])
                    transaction.on_commit(lambda: threading.Thread(
                        target=_send_pending_email,
                        args=_pending_email_args,
                        daemon=True,
                    ).start())

                    if _wants_json(request):
                        return JsonResponse({
                            'success': True,
                            'message': f'مرحباً {user.get_full_name()}! تم إنشاء حسابك بنجاح، حسابك الآن قيد المراجعة',
                            'redirect_url': reverse('core:pending_approval'),
                        })

                    messages.success(request, f'مرحباً {user.get_full_name()}! تم إنشاء حسابك بنجاح، حسابك الآن قيد المراجعة')
                    return redirect('core:pending_approval')
                    
            except Exception as e:
                if _wants_json(request):
                    return JsonResponse({
                        'success': False,
                        'message': public_error(e, 'حدث خطأ أثناء إنشاء الحساب. حاول مرة أخرى أو تواصل مع الدعم الفني.'),
                    }, status=500, json_dumps_params={'ensure_ascii': False})
                messages.error(request, public_error(e))
        elif _wants_json(request):
            errors = _serialize_form_errors(form)
            return JsonResponse({
                'success': False,
                'message': _first_error_message(errors),
                'errors': errors,
            }, status=400, json_dumps_params={'ensure_ascii': False})
    else:
        session_data = request.session.get('reg_step2', {})
        initial_timezone = session_data.get('timezone', get_timezone_for_country(session_data.get('country', DEFAULT_COUNTRY)))
        form = Step3SettingsForm(initial={'timezone': initial_timezone})

    session_data = request.session.get('reg_step2', {})
    session_country = session_data.get('country', DEFAULT_COUNTRY)
    suggested_currency = COUNTRY_CURRENCY_MAP.get(session_country, 'SDG')

    return render(request, 'accounts/register_step3.html', {
        'form': form,
        'step': 3,
        'total_steps': 3,
        'timezone_currency_map_json': json.dumps(TIMEZONE_CURRENCY_MAP, ensure_ascii=False),
        'currency_ar_json': json.dumps(CURRENCY_AR, ensure_ascii=False),
        'plan_limits_json': json.dumps(Tenant.PLAN_LIMITS, ensure_ascii=False),
        'suggested_currency': suggested_currency,
    })


def login_view(request):
    """تسجيل الدخول"""
    
    if request.user.is_authenticated:
        if _wants_json(request):
            return JsonResponse({
                'success': True,
                'redirect_url': reverse('core:admin_dashboard') if request.user.is_superuser else reverse('core:dashboard'),
            }, json_dumps_params={'ensure_ascii': False})
        return redirect('core:admin_dashboard' if request.user.is_superuser else 'core:dashboard')
    
    if request.method == 'POST':
        form = LoginForm(request, data=request.POST)
        if form.is_valid():
            remember_me = form.cleaned_data.get('remember_me', False)
            user = form.get_user()

            if user is not None:
                login(request, user)
                request.tenant = user.tenant
                if user.tenant:
                    log_activity(request, 'تسجيل دخول للنظام', f'المستخدم: {user.get_full_name()}\nاسم الدخول: {user.username}', 'login')

                # Remember me
                if not remember_me:
                    request.session.set_expiry(0)  # Session expires when browser closes

                # Redirect based on user type
                if user.is_superuser:
                    next_url = reverse('core:admin_dashboard')
                else:
                    from apps.core.utils import safe_next_url
                    next_url = safe_next_url(request, request.POST.get('next') or request.GET.get('next'))

                if _wants_json(request):
                    return JsonResponse({
                        'success': True,
                        'message': f'مرحباً {user.get_full_name()}!',
                        'redirect_url': next_url,
                    })

                messages.success(request, f'مرحباً {user.get_full_name()}!')
                return redirect(next_url)
        if _wants_json(request):
            errors = _serialize_form_errors(form)
            return JsonResponse({
                'success': False,
                'message': _first_error_message(errors, default='اسم المستخدم/البريد الإلكتروني أو كلمة المرور غير صحيحة'),
                'errors': errors,
            }, status=400, json_dumps_params={'ensure_ascii': False})
        else:
            messages.error(request, 'اسم المستخدم/البريد الإلكتروني أو كلمة المرور غير صحيحة')
    else:
        form = LoginForm()
    
    return render(request, 'accounts/login.html', {
        'form': form,
    })


def register_step1_api(request):
    request.is_api = True
    return register_step1(request)


def register_step2_api(request):
    request.is_api = True
    return register_step2(request)


def register_step3_api(request):
    request.is_api = True
    return register_step3(request)


def login_api(request):
    request.is_api = True
    return login_view(request)


@login_required
def logout_view(request):
    """تسجيل الخروج"""
    log_activity(request, 'تسجيل خروج من النظام', f'المستخدم: {request.user.get_full_name()}\nاسم الدخول: {request.user.username}', 'login')
    logout(request)
    messages.info(request, 'تم تسجيل الخروج بنجاح')
    return redirect('accounts:login')


@require_POST
@login_required
def login_as_tenant_api(request, tenant_id):
    """تسجيل الدخول كمدير مشترك (للمشرف العام فقط)"""
    if not request.user.is_superuser:
        return JsonResponse({'success': False, 'message': 'غير مصرح'}, status=403, json_dumps_params={'ensure_ascii': False})

    password = request.POST.get('password', '')
    if not request.user.check_password(password):
        return JsonResponse({'success': False, 'message': 'كلمة مرور المشرف غير صحيحة'}, status=400, json_dumps_params={'ensure_ascii': False})

    from apps.core.models import Tenant
    try:
        tenant = Tenant.objects.get(pk=tenant_id)
    except Tenant.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'المشترك غير موجود'}, status=404, json_dumps_params={'ensure_ascii': False})

    target_user = User.objects.filter(tenant=tenant, is_tenant_admin=True, is_active=True).first()
    if target_user is None:
        return JsonResponse({'success': False, 'message': 'لا يوجد مدير نشط لهذا المشترك'}, status=404, json_dumps_params={'ensure_ascii': False})

    impersonator_id = request.user.pk
    target_user.backend = 'django.contrib.auth.backends.ModelBackend'
    request._impersonating = True  # لا يُسجَّل تسجيل الدخول هذا في سجل النشاط
    login(request, target_user)
    request.session['_impersonator_id'] = impersonator_id

    return JsonResponse({'success': True, 'redirect_url': reverse('core:dashboard')}, json_dumps_params={'ensure_ascii': False})


@login_required
def exit_impersonation(request):
    """الخروج من وضع الانتحال والعودة لحساب المشرف"""
    impersonator_id = request.session.get('_impersonator_id')
    if not impersonator_id:
        return redirect('core:dashboard')

    try:
        superuser = User.objects.get(pk=impersonator_id, is_superuser=True)
    except User.DoesNotExist:
        logout(request)
        return redirect('accounts:login')

    superuser.backend = 'django.contrib.auth.backends.ModelBackend'
    login(request, superuser)

    return redirect('core:admin_dashboard')


@login_required
def profile_view(request):
    """الملف الشخصي: عرض البيانات + تعديلها + تغيير كلمة المرور"""
    from django.contrib.auth import update_session_auth_hash
    from .forms import ChangePasswordForm, ProfileForm

    user = request.user
    profile_form = ProfileForm(instance=user)
    password_form = ChangePasswordForm(user)
    open_modal = ''

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'profile':
            profile_form = ProfileForm(request.POST, instance=user)
            if profile_form.is_valid():
                changed = profile_form.changed_data
                profile_form.save()
                if changed:
                    log_activity(request, 'تعديل الملف الشخصي', f'المستخدم: {user.get_full_name()}\nالحقول: {", ".join(changed)}', 'update')
                messages.success(request, 'تم حفظ بيانات الملف الشخصي')
                return redirect('accounts:profile')
            open_modal = 'editProfileModal'
        elif action == 'password':
            password_form = ChangePasswordForm(user, request.POST)
            if password_form.is_valid():
                password_form.save()
                # إبقاء المستخدم مسجلاً بعد تغيير كلمة المرور (تُبطَل جلساته الأخرى)
                update_session_auth_hash(request, password_form.user)
                log_activity(request, 'تغيير كلمة المرور', f'المستخدم: {user.get_full_name()}\nاسم الدخول: {user.username}', 'update')
                messages.success(request, 'تم تغيير كلمة المرور بنجاح')
                return redirect('accounts:profile')
            open_modal = 'changePasswordModal'

    return render(request, 'accounts/profile.html', {
        'user': user,
        'profile_form': profile_form,
        'password_form': password_form,
        'open_modal': open_modal,
    })


def password_reset_request(request):
    """طلب إعادة تعيين كلمة المرور"""
    if request.user.is_authenticated:
        return redirect('core:dashboard')

    if request.method == 'POST':
        form = PasswordResetForm(request.POST)
        if form.is_valid():
            from apps.core import ratelimit
            email = form.cleaned_data['email']
            # حد الطلبات لكل بريد ولكل عنوان، يُحسب سواء وُجد الحساب أم لا (KT-09: لا كشف لوجود الحساب ولا إغراق للبريد)
            k_email = f'reset:{ratelimit.normalize_identity(email)}'
            ip = ratelimit.client_ip(request)
            k_ip = f'reset-ip:{ip}'
            if ratelimit.is_limited(k_email, 3, 3600) or ratelimit.is_limited(k_ip, ratelimit.ip_limit(ip, 10), 3600):
                messages.error(request, 'تجاوزت عدد طلبات استعادة كلمة المرور المسموح بها. حاول مرة أخرى بعد ساعة.')
            else:
                ratelimit.record(k_email)
                ratelimit.record(k_ip)
                user = User.objects.filter(email=email, is_active=True).first()
                if user is not None:
                    uid = urlsafe_base64_encode(force_bytes(user.pk))
                    token = default_token_generator.make_token(user)
                    reset_url = request.build_absolute_uri(
                        reverse('accounts:password_reset_confirm', kwargs={'uidb64': uid, 'token': token})
                    )
                    from apps.core.branding import get_brand_name
                    subject = f'إعادة تعيين كلمة المرور - منصة {get_brand_name()}'
                    message = render_to_string('accounts/email/password_reset_email.html', {
                        'user': user,
                        'reset_url': reset_url,
                        'app_name': get_brand_name(),
                    })
                    try:
                        send_mail(
                            subject=subject,
                            message='',  # Empty for HTML email
                            html_message=message,
                            from_email=None,  # Use DEFAULT_FROM_EMAIL
                            recipient_list=[email],
                            fail_silently=False,
                        )
                    except Exception:
                        logging.getLogger(__name__).exception('password reset mail failed')
                # الرسالة نفسها دائماً: لا تكشف هل البريد مسجل (KT-09)
                messages.success(request, 'إن كان البريد مسجلاً لدينا فقد أُرسل إليه رابط إعادة التعيين.')

    else:
        form = PasswordResetForm()

    return render(request, 'accounts/password_reset_request.html', {
        'form': form,
    })


def password_reset_confirm(request, uidb64, token):
    """تأكيد إعادة تعيين كلمة المرور"""
    if request.user.is_authenticated:
        return redirect('core:dashboard')

    try:
        uid = force_str(urlsafe_base64_decode(uidb64))
        user = User.objects.get(pk=uid)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        user = None

    if user is not None and default_token_generator.check_token(user, token):
        if request.method == 'POST':
            form = SetPasswordForm(request.POST)
            if form.is_valid():
                user.set_password(form.cleaned_data['new_password1'])
                user.save()
                messages.success(request, 'تم تغيير كلمة المرور بنجاح. يمكنك الآن تسجيل الدخول')
                # Stay on the same page instead of redirecting to login
        else:
            form = SetPasswordForm()
    else:
        messages.error(request, 'رابط إعادة التعيين غير صحيح أو منتهي الصلاحية')
        return redirect('accounts:password_reset_request')

    return render(request, 'accounts/password_reset_confirm.html', {
        'form': form,
        'valid_link': True,
    })


def password_reset_complete(request):
    """تم إعادة تعيين كلمة المرور بنجاح"""
    if request.user.is_authenticated:
        return redirect('core:dashboard')

    return render(request, 'accounts/password_reset_complete.html')


# ─────────────────────────────────────────────
#   ACTIVITY LOG
# ─────────────────────────────────────────────

@login_required
def activity_log(request):
    from urllib.parse import urlencode

    from django.core.paginator import Paginator

    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:dashboard')

    me = request.user
    is_admin = me.is_tenant_admin
    # مدير الفرع (مشرف الفرع) يرى نشاط مستخدمي فرعه كلهم؛ بقية مستخدمي الفرع يرون نشاطهم فقط.
    is_branch_manager = bool(not is_admin and me.is_branch_supervisor and me.branch_id)
    can_see_others = is_admin or is_branch_manager

    users_qs = None
    selected_user_id = request.GET.get('user', '').strip()

    if can_see_others:
        from .models import User as AccountUser
        users_qs = AccountUser.objects.filter(tenant=tenant).order_by('first_name', 'username')
        qs = UserActivity.objects.filter(tenant=tenant).select_related('user')
        if is_branch_manager:
            users_qs = users_qs.filter(branch_id=me.branch_id)
            qs = qs.filter(Q(branch_id=me.branch_id) | Q(user__branch_id=me.branch_id))
        if selected_user_id and users_qs.filter(pk=selected_user_id).exists():
            qs = qs.filter(user_id=selected_user_id)
        else:
            selected_user_id = ''
    else:
        selected_user_id = ''
        qs = UserActivity.objects.filter(tenant=tenant, user=me)
        branch = getattr(request, 'branch', None)
        if branch is not None:
            qs = qs.filter(Q(branch=branch) | Q(branch__isnull=True))

    def _parse_date(value):
        try:
            return datetime.strptime(value, '%Y-%m-%d').date()
        except (TypeError, ValueError):
            return None

    date_from_raw = request.GET.get('date_from', '').strip()
    date_to_raw = request.GET.get('date_to', '').strip()
    date_from, date_to = _parse_date(date_from_raw), _parse_date(date_to_raw)
    # نطاق زمني صريح بتوقيت المشترك (لا __date، فهو يحتاج جداول المناطق الزمنية في MySQL)
    if date_from:
        qs = qs.filter(created_at__gte=_tz.make_aware(datetime.combine(date_from, datetime.min.time())))
    if date_to:
        qs = qs.filter(created_at__lt=_tz.make_aware(datetime.combine(date_to + timedelta(days=1), datetime.min.time())))

    paginator = Paginator(qs.order_by('-created_at', '-id'), 24)
    page_obj = paginator.get_page(request.GET.get('page'))
    filter_params = {k: v for k, v in (
        ('user', selected_user_id),
        ('date_from', date_from.isoformat() if date_from else ''),
        ('date_to', date_to.isoformat() if date_to else ''),
    ) if v}

    return render(request, 'accounts/activity_log.html', {
        'activities': page_obj,
        'page_obj': page_obj,
        'total_count': paginator.count,
        'users': users_qs,
        'selected_user_id': selected_user_id,
        'date_from': date_from.isoformat() if date_from else '',
        'date_to': date_to.isoformat() if date_to else '',
        'has_filters': bool(filter_params),
        'filter_qs': urlencode(filter_params),
        'is_admin_view': can_see_others,
        'is_branch_manager_view': is_branch_manager,
    })
