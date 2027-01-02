"""
Stocks Views - عمليات CRUD للمخازن
كل العمليات عبر JSON API (AJAX) + صفحة واحدة للعرض
"""
from apps.core.errors import public_error  # رسائل خطأ بلا نص تقني (KT-11)
from apps.core.io_utils import safe_csv_writer  # حماية التصدير من حقن الصيغ (KT-28)
import json
import csv
from django.db.models.deletion import ProtectedError
from datetime import timedelta
from apps.accounts.activity_service import log_activity
from apps.circulars.services import publish_simple
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.contrib.auth.decorators import login_required
from apps.accounts.decorators import require_permission, branch_scope_exempt
from django.db import transaction
from django.db.models import F, Q
from django.http import HttpResponseNotAllowed, JsonResponse, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone

from apps.circulars.services import publish_circular
from apps.sales.models import StockMovement
from apps.core.utils import dt_ordering, filter_by_branch_via, enforce_branch_ownership, resolve_report_scope

from .forms import StockForm
from .models import Stock, StockQuantity, StockTransfer, StockTransferLine, Stocktake, StocktakeLine, ManufacturingOrder, StockDestruction, StockDestructionLine
from .reports import StocksReportGenerator
from apps.accounts.cost_visibility import can_view_cost
from .scope import opening_balance_stocks
from .services import (
    confirm_stock_transfer, cancel_stock_transfer, confirm_stocktake,
    confirm_manufacturing_order, cancel_manufacturing_order,
    confirm_stock_destruction, cancel_stock_destruction,
)


def _stock_report_scope(request):
    """
    نطاق تقارير المخزن: مثل resolve_report_scope، ويضيف للإدارة في النمط الهجين خيار
    «المخزن المركزي» (?branch=central). يُرجع (branch, is_central_admin, branches, central)،
    ويعلّم الطلب للقوالب: report_central_option (إظهار الخيار) و report_central (المختار).
    """
    branch, is_central_admin, branches_for_filter = resolve_report_scope(request)
    tenant = getattr(request, 'tenant', None)
    central_option = bool(
        is_central_admin and tenant is not None and tenant.has_central_warehouse()
        and request.user.has_perm_key('view_central_reports'))
    central = central_option and request.GET.get('branch') == 'central'
    request.report_central_option = central_option
    request.report_central = central
    return (None if central else branch), is_central_admin, branches_for_filter, central


def _ensure_tenant(request):
    return getattr(request, 'tenant', None)


def _is_locked_main_stock(tenant, stock):
    """النمط المركزي: المخزن الرئيسي (المركزي) نظامي يُنشأ تلقائياً ولا يُعدَّل ولا يُحذف ولا يُعطَّل."""
    return bool(stock.is_central and tenant.is_central_purchasing())


def _serialize_errors(form):
    return {f: [str(e) for e in errs] for f, errs in form.errors.items()}


# ============================================================
# صفحة العرض الرئيسية
# ============================================================

@login_required
@require_permission('view_stocks')
def stock_list(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')

    qs = Stock.objects.for_tenant(tenant).for_branch(getattr(request, 'branch', None))
    total = qs.count()
    active = qs.filter(is_active=True).count()

    # هل يُسمح بإضافة مخزن جديد؟ (حسب الـ version_type و max_stocks)
    can_add = active < tenant.max_stocks

    context = {
        'form': StockForm(tenant=tenant, branch=getattr(request, 'branch', None), show_central_toggle=True),
        'central_exists': Stock.objects.filter(tenant=tenant, is_central=True).exists(),
        'stats': {
            'total': total,
            'active': active,
            'inactive': total - active,
        },
        'can_add': can_add,
        'max_stocks': tenant.max_stocks,
        'version_type': tenant.version_type,
    }
    return render(request, 'stocks/stock_list.html', context)


# ============================================================
# API: جدول البيانات (DataTables)
# ============================================================

@login_required
@require_permission('view_stocks')
def stock_table_api(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return JsonResponse({'success': False, 'message': 'لا يوجد نشاط تجاري'}, status=400)

    draw = int(request.GET.get('draw', 1))
    start = int(request.GET.get('start', 0))
    length = int(request.GET.get('length', 25))
    search_value = request.GET.get('search[value]', '').strip()
    status_filter = request.GET.get('status', '').strip()

    qs = Stock.objects.for_tenant(tenant).for_branch(getattr(request, 'branch', None))
    records_total = qs.count()

    if status_filter == 'active':
        qs = qs.filter(is_active=True)
    elif status_filter == 'inactive':
        qs = qs.filter(is_active=False)

    if search_value:
        qs = qs.filter(
            Q(name__icontains=search_value) |
            Q(code__icontains=search_value) |
            Q(address__icontains=search_value)
        )

    records_filtered = qs.count()

    order_col = request.GET.get('order[0][column]', '0')
    order_dir = request.GET.get('order[0][dir]', 'asc')
    col_name = request.GET.get(f'columns[{order_col}][data]', 'name')
    allowed = {'code': 'code', 'name': 'name',
               'is_active': 'is_active', 'created_at': 'created_at'}
    order_field = allowed.get(col_name, 'name')
    if order_dir == 'desc':
        order_field = f'-{order_field}'

    qs = qs.order_by(*dt_ordering(request, order_field))[start:start + length]

    data = [
        {
            'id': s.id,
            'code': s.code,
            'name': s.name,
            'address': s.address or '-',
            'is_default': s.is_default,
            'is_central': s.is_central,
            'is_active': s.is_active,
        }
        for s in qs
    ]

    return JsonResponse({
        'draw': draw,
        'recordsTotal': records_total,
        'recordsFiltered': records_filtered,
        'data': data,
    })


# ============================================================
# API: إنشاء مخزن
# ============================================================

@login_required
@require_permission('add_stocks')
@transaction.atomic
@branch_scope_exempt('ينشئ مخزناً جديداً يُختم بفرع المنشئ تلقائياً؛ تفريغ is_default عبر كل مخازن الـ tenant هو تصميم متعمَّد (علامة افتراضي واحدة على مستوى النشاط كله لغرض الشراء التلقائي، وليست لكل فرع) — لا قراءة لبيانات فرع آخر')
def stock_create_api(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return JsonResponse({'success': False, 'message': 'لا يوجد نشاط تجاري'}, status=400)
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])

    # التحقق من الحد المسموح به حسب نوع النسخة والباقة
    if not Stock.can_add_stock(tenant):
        if tenant.version_type == 'single_store':
            message = 'نسخة "محل واحد بمخزن واحد" لا تسمح بأكثر من مخزن واحد. يرجى ترقية الباقة لإضافة مخازن متعددة.'
        else:
            message = f'لقد وصلت للحد الأقصى المسموح به ({tenant.max_stocks} مخازن). يرجى ترقية الباقة.'
        return JsonResponse({'success': False, 'message': message}, status=403)

    branch = getattr(request, 'branch', None)
    form = StockForm(request.POST, tenant=tenant, branch=branch)
    if form.is_valid():
        stock = form.save(commit=False)
        stock.tenant = tenant
        stock.created_by = request.user
        stock.updated_by = request.user
        if branch is not None:
            stock.branch = branch
        if stock.is_central:
            stock.branch = None
            stock.is_default = False

        # إذا تم تعيينه كافتراضي، احذف القديم
        # كلتا العمليتين في نفس الـ transaction
        if stock.is_default:
            Stock.objects.for_tenant(tenant).filter(is_default=True).update(is_default=False)

        stock.save()
        # بعد الـ save يُطلق الـ signal الذي يُنشئ StockQuantity تلقائياً
        return JsonResponse({
            'success': True,
            'message': 'تم إضافة المخزن بنجاح',
            'id': stock.id,
        })

    return JsonResponse({
        'success': False,
        'message': 'يرجى التحقق من الحقول المطلوبة',
        'errors': _serialize_errors(form),
    }, status=400)


# ============================================================
# API: تفاصيل مخزن
# ============================================================

@login_required
@require_permission('view_stocks')
def stock_detail_api(request, pk):
    tenant = _ensure_tenant(request)
    if not tenant:
        return JsonResponse({'success': False, 'message': 'لا يوجد نشاط تجاري'}, status=400)

    try:
        stock = Stock.objects.for_tenant(tenant).get(pk=pk)
    except Stock.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'المخزن غير موجود'}, status=404)
    enforce_branch_ownership(request, stock)

    return JsonResponse({
        'success': True,
        'data': {
            'id': stock.id,
            'name': stock.name,
            'code': stock.code,
            'branch': stock.branch_id,
            'address': stock.address,
            'notes': stock.notes,
            'is_active': stock.is_active,
            'is_default': stock.is_default,
            'is_central': stock.is_central,
        },
    })


# ============================================================
# API: تعديل مخزن
# ============================================================

@login_required
@require_permission('change_stocks')
@transaction.atomic
def stock_update_api(request, pk):
    tenant = _ensure_tenant(request)
    if not tenant:
        return JsonResponse({'success': False, 'message': 'لا يوجد نشاط تجاري'}, status=400)
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])

    try:
        stock = Stock.objects.for_tenant(tenant).get(pk=pk)
    except Stock.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'المخزن غير موجود'}, status=404)
    enforce_branch_ownership(request, stock)
    if _is_locked_main_stock(tenant, stock):
        return JsonResponse({'success': False, 'message': 'المخزن الرئيسي نظامي ولا يمكن تعديله أو حذفه.'}, status=400)

    form = StockForm(request.POST, instance=stock, tenant=tenant, branch=getattr(request, 'branch', None))
    if form.is_valid():
        updated = form.save(commit=False)
        updated.updated_by = request.user

        # تغيير الافتراضي + حفظ المخزن في transaction واحدة
        if updated.is_default:
            Stock.objects.for_tenant(tenant).exclude(pk=pk).filter(is_default=True).update(is_default=False)

        updated.save()
        return JsonResponse({'success': True, 'message': 'تم تحديث المخزن بنجاح'})

    return JsonResponse({
        'success': False,
        'message': 'يرجى التحقق من الحقول',
        'errors': _serialize_errors(form),
    }, status=400)


# ============================================================
# API: حذف مخزن
# ============================================================

@login_required
@require_permission('delete_stocks')
def stock_delete_api(request, pk):
    tenant = _ensure_tenant(request)
    if not tenant:
        return JsonResponse({'success': False, 'message': 'لا يوجد نشاط تجاري'}, status=400)
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])

    try:
        stock = Stock.objects.for_tenant(tenant).get(pk=pk)
    except Stock.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'المخزن غير موجود'}, status=404)
    enforce_branch_ownership(request, stock)

    if _is_locked_main_stock(tenant, stock):
        return JsonResponse({'success': False, 'message': 'المخزن الرئيسي نظامي ولا يمكن تعديله أو حذفه.'}, status=400)

    # المخزن المركزي (النمط الهجين): يُحذف كغيره ما لم تكن عليه سجلات. المانع الأوضح هنا؛ والحماية
    # الأخيرة تبقى في ProtectedError أدناه. (النمط المركزي نظامي ومحجوب أعلاه.)
    if stock.is_central and stock.has_linked_records():
        return JsonResponse({
            'success': False,
            'message': 'لا يمكن حذف المخزن المركزي لوجود فواتير أو شحنات أو حركات أو كميات مرتبطة به. '
                       'يمكنك تعطيله إن لم تعد تحتاجه.',
        }, status=400)

    if stock.is_system_default:
        return JsonResponse({
            'success': False,
            'message': 'لا يمكن حذف المخزن الافتراضي النظامي.',
        }, status=400)

    # لا نحذف المخزن الوحيد أو الافتراضي
    if stock.is_default:
        return JsonResponse({
            'success': False,
            'message': 'لا يمكن حذف المخزن الافتراضي. قم بتعيين مخزن آخر كافتراضي أولاً.',
        }, status=400)

    active_count = Stock.objects.for_tenant(tenant).filter(is_active=True).count()
    if active_count <= 1:
        return JsonResponse({
            'success': False,
            'message': 'لا يمكن حذف المخزن الوحيد في النظام.',
        }, status=400)

    stock_name = stock.name
    try:
        stock.delete()
    except ProtectedError:
        return JsonResponse({
            'success': False,
            'message': 'لا يمكن حذف المخزن لوجود حركات أو فواتير مرتبطة به.',
        }, status=400)
    return JsonResponse({'success': True, 'message': f'تم حذف المخزن "{stock_name}" بنجاح'})


# ============================================================
# API: تعيين مخزن كافتراضي
# ============================================================

@login_required
@require_permission('change_stocks')
@transaction.atomic
def stock_set_default_api(request, pk):
    tenant = _ensure_tenant(request)
    if not tenant:
        return JsonResponse({'success': False, 'message': 'لا يوجد نشاط تجاري'}, status=400)
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])

    try:
        stock = Stock.objects.for_tenant(tenant).get(pk=pk)
    except Stock.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'المخزن غير موجود'}, status=404)
    enforce_branch_ownership(request, stock)
    if _is_locked_main_stock(tenant, stock):
        return JsonResponse({'success': False, 'message': 'المخزن الرئيسي نظامي ولا يمكن تعديله أو حذفه.'}, status=400)

    # عمليتان في transaction واحدة: إلغاء الافتراضي القديم + تعيين الجديد
    Stock.objects.for_tenant(tenant).filter(is_default=True).update(is_default=False)
    stock.is_default = True
    stock.save(update_fields=['is_default'])

    return JsonResponse({'success': True, 'message': f'تم تعيين "{stock.name}" كمخزن افتراضي'})


# ============================================================
# صفحة الكميات الافتتاحية
# ============================================================

OWNER_BRANCH_STOCK_MSG = 'الكميات الافتتاحية لمخازن الفروع من اختصاص الفرع نفسه، لا يعدّلها مدير النشاط.'


@login_required
@require_permission('view_stocks')
def opening_balance_list(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')

    stocks = opening_balance_stocks(tenant, getattr(request, 'branch', None)).order_by('-is_default', 'name')
    default_stock = stocks.filter(is_default=True).first() or stocks.first()

    return render(request, 'stocks/opening_balance_list.html', {
        'stocks': stocks,
        'default_stock': default_stock,
    })


# ============================================================
# API: جدول الكميات الافتتاحية (DataTables)
# ============================================================

@login_required
@require_permission('view_stocks')
def opening_balance_table_api(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return JsonResponse({'success': False, 'message': 'لا يوجد نشاط تجاري'}, status=400)

    def fmt_qty(value):
        return str((value or Decimal('0')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))

    stock_id = request.GET.get('stock_id')
    if not stock_id:
        return JsonResponse({'draw': 1, 'recordsTotal': 0, 'recordsFiltered': 0, 'data': []})

    try:
        stock = Stock.objects.for_tenant(tenant).get(id=stock_id, is_active=True)
    except Stock.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'المخزن غير موجود'}, status=404)
    enforce_branch_ownership(request, stock)
    if not opening_balance_stocks(tenant, getattr(request, 'branch', None)).filter(pk=stock.pk).exists():
        return JsonResponse({'success': False, 'message': OWNER_BRANCH_STOCK_MSG}, status=403)

    draw = int(request.GET.get('draw', 1))
    start = int(request.GET.get('start', 0))
    length = int(request.GET.get('length', 25))
    search_value = request.GET.get('search[value]', '').strip()

    qs = StockQuantity.objects.filter(
        tenant=tenant,
        stock=stock,
        item__is_active=True,
        item__item_type__in=['product', 'raw_material', 'semi_finished'],
    ).select_related('item')

    total = qs.count()

    if search_value:
        qs = qs.filter(
            Q(item__name__icontains=search_value)
            | Q(item__sku__icontains=search_value)
            | Q(item__barcode__icontains=search_value)
        )

    filtered = qs.count()
    qs = qs.select_related('item').prefetch_related('item__item_units')
    qs = qs.order_by('-id')[start:start + length]

    data = []
    for sq in qs:
        iu_list = list(sq.item.item_units.order_by('factor'))
        units = [{'id': u.id, 'name': u.name, 'factor': str(u.factor)} for u in iu_list]
        data.append({
            'item_id': sq.item_id,
            'item_name': sq.item.name,
            'sku': sq.item.sku or '—',
            'barcode': sq.item.barcode or '—',
            'current_qty': fmt_qty(sq.quantity),
            'current_qty_raw': str(sq.quantity or Decimal('0')),
            'opening_qty': fmt_qty(sq.opening_quantity),
            'opening_qty_raw': str(sq.opening_quantity or Decimal('0')),
            'reserved_qty': fmt_qty(sq.reserved_quantity),
            'available_qty': fmt_qty(sq.available_quantity),
            'units': units,
        })

    return JsonResponse({
        'draw': draw,
        'recordsTotal': total,
        'recordsFiltered': filtered,
        'data': data,
    })


# ============================================================
# API: حفظ الكميات الافتتاحية (Bulk Update)
# ============================================================

@login_required
@require_permission('change_stocks')
@transaction.atomic
def opening_balance_save_api(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return JsonResponse({'success': False, 'message': 'لا يوجد نشاط تجاري'}, status=400)

    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])

    try:
        body = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'message': 'بيانات غير صالحة'}, status=400)

    stock_id = body.get('stock_id')
    rows = body.get('rows', [])

    if not stock_id:
        return JsonResponse({'success': False, 'message': 'يرجى اختيار المخزن'}, status=400)

    try:
        stock = Stock.objects.for_tenant(tenant).get(id=stock_id, is_active=True)
    except Stock.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'المخزن غير موجود'}, status=404)
    enforce_branch_ownership(request, stock)
    if not opening_balance_stocks(tenant, getattr(request, 'branch', None)).filter(pk=stock.pk).exists():
        return JsonResponse({'success': False, 'message': OWNER_BRANCH_STOCK_MSG}, status=403)

    if not rows:
        return JsonResponse({'success': False, 'message': 'لا توجد تعديلات للحفظ'}, status=400)

    updated_count = 0
    corrections = []  # تعديلات على كمية افتتاحية سبق إدخالها: تُنشر في التعاميم
    for row in rows:
        try:
            item_id = int(row.get('item_id'))
            new_qty = Decimal(str(row.get('quantity', '0'))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        except (TypeError, ValueError, InvalidOperation):
            return JsonResponse({'success': False, 'message': 'قيمة كمية غير صالحة'}, status=400)

        if new_qty < 0:
            return JsonResponse({'success': False, 'message': 'لا يمكن إدخال كمية سالبة'}, status=400)

        try:
            sq = StockQuantity.objects.select_for_update().select_related('item').get(
                tenant=tenant,
                stock=stock,
                item_id=item_id,
            )
        except StockQuantity.DoesNotExist:
            continue

        if sq.item.item_type == 'service':
            continue

        old_opening = sq.opening_quantity or Decimal('0')

        if old_opening == new_qty:
            continue

        is_first_entry = old_opening == Decimal('0')
        current_qty = sq.quantity or Decimal('0')

        if is_first_entry:
            # First entry: user pre-fills with current qty and edits as needed.
            # Set stock directly to new_qty instead of adding delta, so existing
            # stock from purchases isn't double-counted.
            delta = new_qty - current_qty
            sq.quantity = new_qty
            movement_type = 'opening_in'
            notes = 'إدخال الكمية الافتتاحية'
        else:
            # Correction: shift stock by the difference from old opening qty.
            delta = new_qty - old_opening
            sq.quantity = current_qty + delta
            corrections.append({
                'item': sq.item.name, 'old': old_opening, 'new': new_qty,
                'qty_before': current_qty, 'qty_after': sq.quantity,
            })
            movement_type = 'opening_correction'
            notes = f'تصحيح الكمية الافتتاحية: {old_opening:g} ← {new_qty:g}'

        sq.opening_quantity = new_qty
        sq.save(update_fields=['quantity', 'opening_quantity'])

        if delta == 0:
            updated_count += 1
            continue

        direction = 'in' if delta > 0 else 'out'
        StockMovement.objects.create(
            tenant=tenant,
            item=sq.item,
            stock=stock,
            movement_type=movement_type,
            direction=direction,
            quantity=abs(delta),
            unit_cost=sq.item.cost_price or Decimal('0'),
            movement_date=timezone.localdate(),
            reference_type='opening_balance',
            reference_id=sq.id,
            balance_after=sq.quantity,
            notes=notes,
        )

        updated_count += 1

    if corrections:
        publish_circular(
            request, event_key='stock.opening_edit', object_label=stock.name,
            message=_opening_edit_message(request, stock, corrections),
            before={c['item']: _qty_text(c['old']) for c in corrections},
            after={c['item']: _qty_text(c['new']) for c in corrections},
        )

    return JsonResponse({
        'success': True,
        'message': f'تم حفظ {updated_count} بند بنجاح',
        'updated_count': updated_count,
    })


def _qty_text(value):
    """كمية بلا أصفار زائدة (10.0000 ← 10)."""
    return format(Decimal(value).normalize(), 'f')


def _opening_edit_message(request, stock, corrections):
    who = request.user.get_full_name() or request.user.username
    lines = [
        f'{c["item"]}: الافتتاحية من {_qty_text(c["old"])} إلى {_qty_text(c["new"])} '
        f'(الرصيد الحالي من {_qty_text(c["qty_before"])} إلى {_qty_text(c["qty_after"])})'
        for c in corrections[:5]
    ]
    more = f' و{len(corrections) - 5} أصناف أخرى' if len(corrections) > 5 else ''
    return f'عدّل {who} الكمية الافتتاحية في المخزن «{stock.name}»: ' + '؛ '.join(lines) + more


# ============================================================
# صفحة أرصدة المخزون (عرض فقط)
# ============================================================

@login_required
@require_permission('view_stock_quantities')
def stock_quantities_list(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')

    stocks = Stock.objects.for_tenant(tenant).for_branch(getattr(request, 'branch', None)).filter(is_active=True).order_by('-is_default', 'name')
    default_stock = stocks.filter(is_default=True).first() or stocks.first()

    return render(request, 'stocks/stock_quantities_list.html', {
        'stocks': stocks,
        'default_stock': default_stock,
    })

# ترتيب أعمدة جدول أرصدة المخزون (فهرس العمود في الجدول → حقل الترتيب)
_QTY_ORDER_SINGLE = {
    0: 'item__name', 1: 'item__sku', 2: 'item__barcode', 3: 'stock__name',
    4: 'item__unit__name', 5: 'quantity', 6: 'reserved_quantity', 7: 'available_sort',
}
_QTY_ORDER_AGG = {
    0: 'item__name', 1: 'item__sku', 2: 'item__barcode',
    4: 'item__unit__name', 5: 'total_quantity', 6: 'total_reserved', 7: 'available_sort',
}


def _qty_ordering(request, mapping, default):
    """يحوّل order[0][column]/dir القادمين من DataTables إلى قائمة order_by آمنة."""
    try:
        field = mapping.get(int(request.GET.get('order[0][column]', '')))
    except (TypeError, ValueError):
        field = None
    if not field:
        return [default]
    prefix = '-' if request.GET.get('order[0][dir]', 'asc') == 'desc' else ''
    return [prefix + field, default]



@login_required
@require_permission('view_stock_quantities')
def stock_quantities_table_api(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return JsonResponse({'success': False, 'message': 'لا يوجد نشاط تجاري'}, status=400)

    stock_id = request.GET.get('stock_id', '')
    draw = int(request.GET.get('draw', 1))
    start = int(request.GET.get('start', 0))
    length = int(request.GET.get('length', 25))
    search_value = request.GET.get('search[value]', '').strip()

    def fmt(v):
        return str((v or Decimal('0')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))

    if stock_id:
        # ── مخزن محدد ──────────────────────────────────────────────────
        qs = StockQuantity.objects.filter(
            tenant=tenant,
            item__is_active=True,
            item__item_type__in=['product', 'raw_material', 'semi_finished'],
            stock_id=stock_id,
        ).select_related('item', 'stock').prefetch_related('item__item_units')

        total = qs.count()

        if search_value:
            qs = qs.filter(
                Q(item__name__icontains=search_value)
                | Q(item__sku__icontains=search_value)
                | Q(item__barcode__icontains=search_value)
            )

        filtered = qs.count()
        qs = qs.annotate(available_sort=F('quantity') - F('reserved_quantity'))
        qs = qs.order_by(*_qty_ordering(request, _QTY_ORDER_SINGLE, '-id'))[start:start + length]

        data = []
        for sq in qs:
            threshold = sq.min_quantity or sq.item.min_quantity or 0
            is_low = sq.item.item_type != 'service' and sq.quantity <= threshold
            is_zero = sq.quantity == Decimal('0')
            data.append({
                'item_name': sq.item.name,
                'sku': sq.item.sku or '—',
                'barcode': sq.item.barcode or '—',
                'stock_name': sq.stock.name,
                'unit': sq.item.base_unit_name or '—',
                'quantity': fmt(sq.quantity),
                'reserved': fmt(sq.reserved_quantity),
                'available': fmt(sq.available_quantity),
                'is_low': is_low,
                'is_zero': is_zero,
            })

    else:
        # ── كل المخازن: تجميع الكميات لكل صنف ────────────────────────
        from django.db.models import Sum
        from apps.items.models import Item as ItemModel

        agg_qs = (
            StockQuantity.objects
            .filter(tenant=tenant, item__is_active=True,
                    item__item_type__in=['product', 'raw_material', 'semi_finished'])
        )
        agg_qs = filter_by_branch_via(agg_qs, getattr(request, 'branch', None), field='stock__branch')
        agg_qs = (
            agg_qs
            .values('item_id')
            .annotate(
                total_quantity=Sum('quantity'),
                total_reserved=Sum('reserved_quantity'),
            )
        )

        if search_value:
            agg_qs = agg_qs.filter(
                Q(item__name__icontains=search_value)
                | Q(item__sku__icontains=search_value)
                | Q(item__barcode__icontains=search_value)
            )

        total = filtered = agg_qs.count()
        agg_qs = agg_qs.annotate(available_sort=F('total_quantity') - F('total_reserved'))
        agg_page = list(agg_qs.order_by(*_qty_ordering(request, _QTY_ORDER_AGG, '-item_id'))[start:start + length])

        item_ids = [r['item_id'] for r in agg_page]
        items_map = {
            item.id: item
            for item in ItemModel.objects.filter(id__in=item_ids).prefetch_related('item_units')
        }

        data = []
        for row in agg_page:
            item = items_map.get(row['item_id'])
            if not item:
                continue
            qty = row['total_quantity'] or Decimal('0')
            reserved = row['total_reserved'] or Decimal('0')
            available = qty - reserved
            threshold = item.min_quantity or Decimal('0')
            is_low = qty <= threshold
            is_zero = qty == Decimal('0')
            data.append({
                'item_name': item.name,
                'sku': item.sku or '—',
                'barcode': item.barcode or '—',
                'stock_name': 'إجمالي كل المخازن',
                'unit': item.base_unit_name or '—',
                'quantity': fmt(qty),
                'reserved': fmt(reserved),
                'available': fmt(available),
                'is_low': is_low,
                'is_zero': is_zero,
            })

    return JsonResponse({
        'draw': draw,
        'recordsTotal': total,
        'recordsFiltered': filtered,
        'data': data,
    })


# ============================================================
# REPORTS - تقارير المخزن
# ============================================================

@login_required
@require_permission('view_stocks_summary_report')
def stocks_summary_report(request):
    """تقرير ملخص المخزن"""
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    generator = StocksReportGenerator(tenant, branch=branch, central=central)
    report_data = generator.get_summary_report()

    return render(request, 'stocks/reports/summary.html', {
        'report': report_data,
        'section': 'stocks_reports',
        'report_type': 'summary',
        'is_central_admin': is_central_admin,
        'branches_for_filter': branches_for_filter,
        'selected_branch': branch,
    })


@login_required
@require_permission('view_stocks_summary_report')
def stocks_summary_report_export(request):
    """تصدير تقرير ملخص المخزن"""
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    generator = StocksReportGenerator(tenant, branch=branch, central=central)
    report_data = generator.get_summary_report()

    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="stocks_summary.csv"'
    response.write('\ufeff')  # BOM for Excel

    writer = safe_csv_writer(response)
    writer.writerow(['البند', 'القيمة'])
    
    show_cost = can_view_cost(request.user)
    for key, value in report_data['summary'].items():
        if not show_cost and 'value' in key:
            continue
        writer.writerow([key, value])

    return response


@login_required
@require_permission('view_stocks_by_item_report')
def stocks_by_item_report(request):
    """تقرير المخزن حسب المنتج"""
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    generator = StocksReportGenerator(tenant, branch=branch, central=central)
    report_data = generator.get_by_item_report()

    return render(request, 'stocks/reports/by_item.html', {
        'report': report_data,
        'section': 'stocks_reports',
        'report_type': 'by_item',
        'is_central_admin': is_central_admin,
        'branches_for_filter': branches_for_filter,
        'selected_branch': branch,
    })


@login_required
@require_permission('view_stocks_by_item_report')
def stocks_by_item_report_export(request):
    """تصدير تقرير المخزن حسب المنتج"""
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    generator = StocksReportGenerator(tenant, branch=branch, central=central)
    report_data = generator.get_by_item_report()

    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="stocks_by_item.csv"'
    response.write('\ufeff')

    writer = safe_csv_writer(response)
    show_cost = can_view_cost(request.user)
    writer.writerow(['المنتج', 'الوحدة', 'الكمية المتاحة', 'الكمية المحجوزة', 'إجمالي الكمية', 'القيمة الإجمالية'][:None if show_cost else -1])

    for item in report_data['data']:
        writer.writerow([
            item['item_name'],
            item['item_unit'],
            item['total_available'],
            item['total_reserved'],
            item['total_quantity'],
            item['total_value']
        ][:None if show_cost else -1])

    return response


@login_required
@require_permission('view_stocks_by_category_report')
def stocks_by_category_report(request):
    """تقرير المخزن حسب الفئة"""
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    generator = StocksReportGenerator(tenant, branch=branch, central=central)
    report_data = generator.get_by_category_report()

    return render(request, 'stocks/reports/by_category.html', {
        'report': report_data,
        'section': 'stocks_reports',
        'report_type': 'by_category',
        'is_central_admin': is_central_admin,
        'branches_for_filter': branches_for_filter,
        'selected_branch': branch,
    })


@login_required
@require_permission('view_stocks_by_category_report')
def stocks_by_category_report_export(request):
    """تصدير تقرير المخزن حسب الفئة"""
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    generator = StocksReportGenerator(tenant, branch=branch, central=central)
    report_data = generator.get_by_category_report()

    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="stocks_by_category.csv"'
    response.write('\ufeff')

    writer = safe_csv_writer(response)
    show_cost = can_view_cost(request.user)
    writer.writerow(['الفئة', 'عدد المنتجات', 'الكمية المتاحة', 'الكمية المحجوزة', 'إجمالي الكمية', 'القيمة الإجمالية'][:None if show_cost else -1])

    for category in report_data['data']:
        writer.writerow([
            category['category_name'],
            category['item_count'],
            category['total_available'],
            category['total_reserved'],
            category['total_quantity'],
            category['total_value']
        ][:None if show_cost else -1])

    return response


@login_required
@require_permission('view_stocks_by_location_report')
def stocks_by_stock_report(request):
    """تقرير المخزن حسب الموقع"""
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    # Optional stock filter
    stock_id = request.GET.get('stock_id')

    generator = StocksReportGenerator(tenant, branch=branch, central=central)
    report_data = generator.get_by_stock_report(stock_id=stock_id)

    # stocks list for dropdown
    stocks_list = Stock.objects.filter(tenant=tenant, is_active=True).for_branch(branch, strict=True).order_by('name')

    return render(request, 'stocks/reports/by_stock.html', {
        'report': report_data,
        'section': 'stocks_reports',
        'report_type': 'by_stock',
        'stocks': stocks_list,
        'selected_stock_id': stock_id,
        'is_central_admin': is_central_admin,
        'branches_for_filter': branches_for_filter,
        'selected_branch': branch,
    })


@login_required
@require_permission('view_stocks_by_location_report')
def stocks_by_stock_report_export(request):
    """تصدير تقرير المخزن حسب الموقع"""
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    stock_id = request.GET.get('stock_id')

    generator = StocksReportGenerator(tenant, branch=branch, central=central)
    report_data = generator.get_by_stock_report(stock_id=stock_id)

    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="stocks_by_location.csv"'
    response.write('\ufeff')

    writer = safe_csv_writer(response)
    show_cost = can_view_cost(request.user)
    writer.writerow(['المخزن', 'عدد المنتجات', 'الكمية المتاحة', 'الكمية المحجوزة', 'إجمالي الكمية', 'القيمة الإجمالية'][:None if show_cost else -1])

    for stock in report_data['data']:
        writer.writerow([
            stock['stock_name'],
            stock['item_count'],
            stock['total_available'],
            stock['total_reserved'],
            stock['total_quantity'],
            stock['total_value']
        ][:None if show_cost else -1])

    return response



# ─────────────────────────────────────────────────────────────────
#   NEW REPORTS: Item Movement / Low Stock Alert
# ─────────────────────────────────────────────────────────────────

def _parse_date(value):
    if not value:
        return None
    try:
        from datetime import datetime
        return datetime.strptime(value, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return None


@login_required
@require_permission('view_stocks_item_movement_report')
def stocks_item_movement_report(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    item_id = request.GET.get('item_id') or None
    stock_id = request.GET.get('stock_id') or None
    start_date = _parse_date(request.GET.get('start_date')) or (timezone.localdate() - timedelta(days=30))
    end_date = _parse_date(request.GET.get('end_date')) or timezone.localdate()

    generator = StocksReportGenerator(tenant, start_date, end_date, branch=branch, central=central)
    from apps.core.pdf import PAGE_PARAM
    page = None if request.GET.get(PAGE_PARAM) else request.GET.get('page', 1)
    report = generator.get_item_movement_report(item_id=item_id, stock_id=stock_id, page=page)
    page_query = request.GET.copy()
    page_query.pop('page', None)

    selected_item_name = ''
    if item_id:
        selected_item = next((i for i in report['items'] if str(i.id) == str(item_id)), None)
        if selected_item:
            selected_item_name = selected_item.name

    return render(request, 'stocks/reports/item_movement.html', {
        'report': report,
        'page_query': page_query.urlencode(),
        'start_date': start_date,
        'end_date': end_date,
        'selected_item_id': item_id,
        'selected_item_name': selected_item_name,
        'selected_stock_id': stock_id,
        'section': 'stocks_reports',
        'is_central_admin': is_central_admin,
        'branches_for_filter': branches_for_filter,
        'selected_branch': branch,
    })


@login_required
@require_permission('view_stocks_item_movement_report')
def stocks_item_movement_report_export(request):
    import csv
    from django.http import HttpResponse

    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    item_id = request.GET.get('item_id') or None
    stock_id = request.GET.get('stock_id') or None
    start_date = _parse_date(request.GET.get('start_date')) or (timezone.localdate() - timedelta(days=30))
    end_date = _parse_date(request.GET.get('end_date')) or timezone.localdate()

    report = StocksReportGenerator(tenant, start_date, end_date, branch=branch, central=central).get_item_movement_report(item_id=item_id, stock_id=stock_id)

    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="item_movement_{end_date}.csv"'
    response.write('﻿')
    writer = safe_csv_writer(response)
    writer.writerow(['تاريخ الحركة', 'المنتج', 'المخزن', 'نوع الحركة', 'دخول', 'خروج', 'الرصيد بعد'])
    for row in report['data']:
        writer.writerow([row['movement_date'], row['item_name'], row['stock_name'], row['movement_type'], row['quantity_in'], row['quantity_out'], row['balance_after']])
    return response


@login_required
@require_permission('view_stocks_low_stock_report')
def stocks_low_stock_report(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    report = StocksReportGenerator(tenant, branch=branch, central=central).get_low_stock_report()

    return render(request, 'stocks/reports/low_stock.html', {
        'report': report,
        'section': 'stocks_reports',
        'is_central_admin': is_central_admin,
        'branches_for_filter': branches_for_filter,
        'selected_branch': branch,
    })


@login_required
@require_permission('view_stocks_low_stock_report')
def stocks_low_stock_report_export(request):
    import csv
    from django.http import HttpResponse

    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    report = StocksReportGenerator(tenant, branch=branch, central=central).get_low_stock_report()
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="low_stock_alert.csv"'
    response.write('﻿')
    writer = safe_csv_writer(response)
    writer.writerow(['المنتج', 'الوحدة', 'المخزن', 'الكمية', 'المتاح', 'الحد الأدنى', 'العجز'])
    for row in report['data']:
        writer.writerow([row['item_name'], row['item_unit'], row['stock_name'], row['quantity'], row['available'], row['min_quantity'], row['shortage']])
    return response


# ─────────────────────────────────────────────────────────────────
#   CONTROLLED SUBSTANCES REGISTER (Pharmacy only)
# ─────────────────────────────────────────────────────────────────

@login_required
@require_permission('view_stocks_controlled_substances_report')
def stocks_controlled_substances_report(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    start_date = _parse_date(request.GET.get('start_date')) or (timezone.localdate() - timedelta(days=30))
    end_date = _parse_date(request.GET.get('end_date')) or timezone.localdate()

    report = StocksReportGenerator(tenant, start_date, end_date, branch=branch, central=central).get_controlled_substances_report()

    return render(request, 'stocks/reports/controlled_substances.html', {
        'report': report,
        'start_date': start_date,
        'end_date': end_date,
        'section': 'stocks_reports',
        'is_central_admin': is_central_admin,
        'branches_for_filter': branches_for_filter,
        'selected_branch': branch,
    })


@login_required
@require_permission('view_stocks_controlled_substances_report')
def stocks_controlled_substances_report_export(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    start_date = _parse_date(request.GET.get('start_date')) or (timezone.localdate() - timedelta(days=30))
    end_date = _parse_date(request.GET.get('end_date')) or timezone.localdate()

    report = StocksReportGenerator(tenant, start_date, end_date, branch=branch, central=central).get_controlled_substances_report()

    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="controlled_substances_{end_date}.csv"'
    response.write('﻿')
    writer = safe_csv_writer(response)
    writer.writerow(['التاريخ', 'الصنف', 'المادة الفعالة', 'المخزن', 'نوع الحركة', 'الاتجاه', 'الكمية', 'الرصيد بعد', 'المرجع', 'المستخدم', 'ملاحظات'])
    for row in report['data']:
        writer.writerow([row['movement_date'], row['item_name'], row['generic_name'], row['stock_name'], row['movement_type'], row['direction'], row['quantity'], row['balance_after'], row['reference_type'], row['user'], row['notes']])
    return response


# ─────────────────────────────────────────────────────────────────
#   INVENTORY VALUATION REPORT
# ─────────────────────────────────────────────────────────────────

@login_required
@require_permission('view_stocks_valuation_report')
def stocks_valuation_report(request):
    if not can_view_cost(request.user):
        return redirect('core:no_permission')
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    report = StocksReportGenerator(tenant, branch=branch, central=central).get_valuation_report()

    return render(request, 'stocks/reports/valuation.html', {
        'report': report,
        'section': 'stocks_reports',
        'is_central_admin': is_central_admin,
        'branches_for_filter': branches_for_filter,
        'selected_branch': branch,
        'can_update_rate': not request.user.branch_id and request.user.has_perm_key('change_tenant_settings'),
    })


@login_required
@require_permission('view_stocks_valuation_report')
def stocks_valuation_report_export(request):
    if not can_view_cost(request.user):
        return redirect('core:no_permission')
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    report = StocksReportGenerator(tenant, branch=branch, central=central).get_valuation_report()
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="inventory_valuation.csv"'
    response.write('﻿')
    writer = safe_csv_writer(response)
    hc = report['hc']
    money_keys = ('cost_price', 'total_value', 'selling_price', 'total_sale', 'total_profit')
    titles = ('سعر التكلفة', 'القيمة بالتكلفة', 'سعر البيع', 'القيمة بالبيع', 'الربح المتوقع')

    def amounts(source):
        """المبالغ بالعملة المحلية، ثم أعمدة العملة الصعبة لمن يعمل بها فقط."""
        out = [source.get(key, '') for key in money_keys]
        return out + [source.get(f'{key}_hc', '') for key in money_keys] if hc else out

    header = ['المنتج', 'الوحدة', 'الفئة', 'الكمية', *titles]
    if hc:
        header += [f'{title} ({tenant.hard_currency or "USD"})' for title in titles]
    writer.writerow(header)
    for cat in report['categories']:
        for row in cat['items']:
            writer.writerow([row['item_name'], row['item_unit'], row['category_name'], row['total_qty'], *amounts(row)])
        writer.writerow(['', '', f'إجمالي {cat["name"]}', '', *amounts(cat)])
        writer.writerow([])
    writer.writerow(['', '', 'الإجمالي الكلي', '', *amounts(report['summary'])])
    if hc:
        writer.writerow([])
        writer.writerow(['سعر الصرف المستخدم', hc['rate_display'],
                         'تاريخ تحديث السعر', hc['updated_on'].isoformat() if hc['updated_on'] else 'غير معروف'])
    return response


# ─────────────────────────────────────────────────────────────────
#   NON-MOVING ITEMS REPORT
# ─────────────────────────────────────────────────────────────────

@login_required
@require_permission('view_stocks_non_moving_report')
def stocks_non_moving_report(request):
    from datetime import date as date_type
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    start_date = request.GET.get('start_date')
    end_date = request.GET.get('end_date')

    if start_date:
        try:
            from datetime import datetime
            start_date = datetime.strptime(start_date, '%Y-%m-%d').date()
        except ValueError:
            start_date = None
    if end_date:
        try:
            from datetime import datetime
            end_date = datetime.strptime(end_date, '%Y-%m-%d').date()
        except ValueError:
            end_date = None

    start_date = start_date or (timezone.localdate() - timedelta(days=30))
    end_date = end_date or timezone.localdate()

    report = StocksReportGenerator(tenant, start_date, end_date, branch=branch, central=central).get_non_moving_report()

    return render(request, 'stocks/reports/non_moving.html', {
        'report': report,
        'start_date': start_date,
        'end_date': end_date,
        'section': 'stocks_reports',
        'is_central_admin': is_central_admin,
        'branches_for_filter': branches_for_filter,
        'selected_branch': branch,
    })


@login_required
@require_permission('view_stocks_non_moving_report')
def stocks_non_moving_report_export(request):
    from datetime import datetime
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    branch, is_central_admin, branches_for_filter, central = _stock_report_scope(request)

    start_date_str = request.GET.get('start_date')
    end_date_str = request.GET.get('end_date')
    try:
        start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date() if start_date_str else None
        end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date() if end_date_str else None
    except ValueError:
        start_date = end_date = None

    start_date = start_date or (timezone.localdate() - timedelta(days=30))
    end_date = end_date or timezone.localdate()

    report = StocksReportGenerator(tenant, start_date, end_date, branch=branch, central=central).get_non_moving_report()
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="non_moving_items.csv"'
    response.write('﻿')
    writer = safe_csv_writer(response)
    writer.writerow([f'الفترة المرجعية: {start_date} إلى {end_date}'])
    writer.writerow([])
    show_cost = can_view_cost(request.user)
    cost_hdr = ['سعر التكلفة', 'القيمة'] if show_cost else []
    writer.writerow(['المنتج', 'الوحدة', 'الفئة', 'الكمية', *cost_hdr, 'آخر حركة', 'أيام الركود'])
    for row in report['data']:
        cost_vals = [row['cost_price'], row['total_value']] if show_cost else []
        writer.writerow([row['item_name'], row['item_unit'], row['category_name'],
                         row['total_qty'], *cost_vals,
                         row['last_movement_date'] or '—', row['days_idle'] or '—'])
    return response


# ============================================================
# تحويلات المخزون
# ============================================================

TRANSFER_STATUS_LABELS = {
    'draft': 'مسودة', 'confirmed': 'مؤكد', 'in_transit': 'في الطريق',
    'received': 'تم الاستلام', 'cancelled': 'ملغي',
}
TRANSFER_STATUS_COLORS = {
    'draft': 'secondary', 'confirmed': 'success', 'in_transit': 'warning',
    'received': 'success', 'cancelled': 'danger',
}


def _branch_side_only(view):
    """
    في نسخة الفروع التحويلات شغل الفروع وحدها: الفرع المحوِّل يرسل والمستلِم يعتمد.
    مدير النشاط (بلا فرع) لا يدخلها؛ النسخ بلا فروع غير متأثرة.
    """
    from functools import wraps

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        from django.http import Http404
        tenant = _ensure_tenant(request)
        if tenant and tenant.version_type == 'multi_branch' and getattr(request, 'branch', None) is None:
            raise Http404
        return view(request, *args, **kwargs)
    return wrapper


def _transfers_qs(request, tenant):
    """
    تحويلات نطاق الطلب: بلا فرع (نسخة بلا فروع) كلها؛ الفرع ما أرسله (بمسوداته) وما وصله
    من فروع أخرى بعد إرساله فقط — مسودة الفرع المحوِّل لا تظهر للفرع المستلِم.
    """
    qs = StockTransfer.objects.for_tenant(tenant)
    branch = getattr(request, 'branch', None)
    if branch is None:
        return qs
    outgoing = filter_by_branch_via(qs, branch, field='from_stock__branch')
    incoming = filter_by_branch_via(qs, branch, field='to_stock__branch').exclude(status='draft')
    return outgoing | incoming


def _get_transfer(request, tenant, pk):
    from django.http import Http404
    transfer = (
        _transfers_qs(request, tenant)
        .select_related('from_stock__branch', 'to_stock__branch', 'received_by', 'settled_by', 'shortage_destruction')
        .filter(pk=pk).first()
    )
    if transfer is None:
        raise Http404
    enforce_branch_ownership(request, transfer, field=['from_stock__branch', 'to_stock__branch'])
    return transfer


def _transfer_side(request, transfer):
    """admin (نسخة بلا فروع) | sender (فرع المخزن المحوِّل) | receiver (فرع المخزن المستلِم)."""
    branch = getattr(request, 'branch', None)
    if branch is None:
        return 'admin'
    if transfer.from_stock.branch_id == branch.id:
        return 'sender'
    return 'receiver'


def _stock_label(stock, with_branch):
    return f'{stock.name} — {stock.branch.name}' if with_branch and stock.branch_id else stock.name


def _notify_transfer(transfer, branch, title, message):
    """إشعار لفرع أحد طرفي التحويل."""
    from django.urls import reverse
    from apps.notifications.models import Notification
    Notification.objects.create(
        tenant=transfer.tenant, branch=branch, notification_type='transfer_done',
        title=title, message=message,
        link=reverse('stocks:transfer_detail', args=[transfer.pk]), priority='medium')


@login_required
@require_permission('transfer_stocks')
@_branch_side_only
def transfer_list(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')

    branch = getattr(request, 'branch', None)
    qs = _transfers_qs(request, tenant)
    stats = {
        'total':      qs.count(),
        'draft':      qs.filter(status='draft').count(),
        'confirmed':  qs.filter(status__in=['confirmed', 'received']).count(),
        'in_transit': qs.filter(status='in_transit').count(),
        'pending_shortage': qs.filter(shortage_status='pending').count(),
        'cancelled':  qs.filter(status='cancelled').count(),
    }
    stocks = Stock.objects.for_tenant(tenant).for_branch(branch).filter(is_active=True)
    return render(request, 'stocks/transfer_list.html', {
        'stats': stats, 'stocks': stocks,
        'multi_branch': tenant.version_type == 'multi_branch',
    })


@login_required
@require_permission('transfer_stocks')
@_branch_side_only
def transfer_table_api(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return JsonResponse({'error': 'no tenant'}, status=400)

    draw     = int(request.GET.get('draw', 1))
    start    = int(request.GET.get('start', 0))
    length   = int(request.GET.get('length', 25))
    search   = request.GET.get('search[value]', '').strip()
    status_f = request.GET.get('status', '').strip()
    stock_f  = request.GET.get('stock_id', '').strip()

    branch = getattr(request, 'branch', None)
    qs = _transfers_qs(request, tenant).select_related('from_stock__branch', 'to_stock__branch')
    total = qs.count()

    if status_f == 'pending_shortage':
        qs = qs.filter(shortage_status='pending')
    elif status_f:
        qs = qs.filter(status=status_f)
    if stock_f:
        qs = qs.filter(Q(from_stock_id=stock_f) | Q(to_stock_id=stock_f))
    if search:
        qs = qs.filter(
            Q(transfer_number__icontains=search) |
            Q(from_stock__name__icontains=search) |
            Q(to_stock__name__icontains=search) |
            Q(notes__icontains=search)
        )

    filtered = qs.count()
    qs = qs.order_by('-id')[start:start + length]

    rows = []
    for t in qs:
        badge = (
            f'<span class="badge bg-{TRANSFER_STATUS_COLORS.get(t.status, "secondary")}">'
            f'{TRANSFER_STATUS_LABELS.get(t.status, t.status)}</span>'
        )
        if t.shortage_status == 'pending':
            badge += ' <span class="badge bg-danger">ناقص بانتظار التسوية</span>'
        elif t.has_difference:
            badge += ' <span class="badge bg-light text-dark border">فيه فرق</span>'
        direction = ''
        if t.is_inter_branch:
            if branch is None:
                direction = 'بين فرعين'
            else:
                direction = 'صادر' if t.from_stock.branch_id == branch.id else 'وارد'
        rows.append({
            'DT_RowId': f'row_{t.id}',
            'transfer_number': t.transfer_number,
            'transfer_date': str(t.transfer_date),
            'from_stock': _stock_label(t.from_stock, t.is_inter_branch),
            'to_stock': _stock_label(t.to_stock, t.is_inter_branch),
            'direction': direction,
            'status_badge': badge,
            'status': t.status,
            'total_lines': t.lines.count(),
            'id': t.id,
        })

    return JsonResponse({'draw': draw, 'recordsTotal': total, 'recordsFiltered': filtered, 'data': rows})


@login_required
@require_permission('transfer_stocks')
@_branch_side_only
def transfer_create(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')

    from apps.items.models import Item
    from .branch_transfer_services import is_inter_branch
    branch = getattr(request, 'branch', None)
    active = Stock.objects.for_tenant(tenant).exclude(is_central=True).filter(is_active=True)
    stocks = active.for_branch(branch)
    # الوجهة: مخازن الفرع نفسه، ومخازن الفروع الأخرى (أسماؤها فقط، بلا أرصدتها) للتحويل بين الفروع.
    multi_branch = tenant.version_type == 'multi_branch'
    dest_stocks = active.select_related('branch').order_by('branch__name', 'name') if multi_branch else stocks
    items   = Item.objects.for_tenant(tenant).filter(is_active=True, item_type__in=['product', 'material'])

    if request.method == 'POST':
        try:
            data = json.loads(request.body)
        except (json.JSONDecodeError, ValueError):
            data = request.POST.dict()

        from_id   = data.get('from_stock')
        to_id     = data.get('to_stock')
        tdate     = data.get('transfer_date') or str(timezone.localdate())
        notes     = data.get('notes', '')
        lines_raw = data.get('lines', [])

        errors = {}
        if not from_id:
            errors['from_stock'] = ['المخزن المرسِل مطلوب']
        if not to_id:
            errors['to_stock'] = ['المخزن المستلِم مطلوب']
        if from_id and to_id and str(from_id) == str(to_id):
            errors['to_stock'] = ['يجب أن يكون المخزنان مختلفَين']
        if not lines_raw:
            errors['lines'] = ['أضف بنداً واحداً على الأقل']

        if errors:
            first_msg = next(iter(errors.values()))[0]
            return JsonResponse({'success': False, 'message': first_msg, 'errors': errors}, status=400)

        try:
            from_stock = Stock.objects.for_tenant(tenant).get(pk=from_id)
            to_stock   = Stock.objects.for_tenant(tenant).get(pk=to_id)
        except Stock.DoesNotExist:
            return JsonResponse({'success': False, 'message': 'مخزن غير موجود'}, status=400)
        # لا يُشترط أن to_stock يخص فرع المستخدم — إرسال بضاعة لفرع آخر عملية
        # مشروعة؛ لكن لا يمكنه السحب من مخزن لا يملكه (from_stock تحديداً)،
        # بنفس منطق treasury_transfer_api (راجع apps/treasury/views.py).
        enforce_branch_ownership(request, from_stock)
        if from_stock.is_central or to_stock.is_central:
            return JsonResponse({'success': False, 'message': 'التحويل من/إلى المخزن المركزي يتم عبر «الشحنات» فقط.'}, status=400)
        if not to_stock.is_active:
            return JsonResponse({'success': False, 'message': 'المخزن المستلِم غير نشط.'}, status=400)

        try:
            with transaction.atomic():
                transfer = StockTransfer.objects.create(
                    tenant=tenant,
                    from_stock=from_stock,
                    to_stock=to_stock,
                    transfer_date=tdate,
                    notes=notes,
                    is_inter_branch=is_inter_branch(from_stock, to_stock),
                    created_by=request.user, updated_by=request.user,
                )
                for ln in lines_raw:
                    item_id = ln.get('item_id')
                    try:
                        qty = Decimal(str(ln.get('quantity', 0)).strip() or '0')
                    except (InvalidOperation, ValueError):
                        qty = None
                    if qty is None or not qty.is_finite():   # المراجع الثاني (B4): NaN كان يعطي خطأ 500
                        raise ValueError('كمية أحد بنود التحويل ليست رقماً صالحاً.')
                    if not item_id or qty <= 0:
                        continue
                    try:
                        item = Item.objects.for_tenant(tenant).get(pk=item_id)
                    except Item.DoesNotExist:
                        continue
                    StockTransferLine.objects.create(
                        tenant=tenant, transfer=transfer, item=item, quantity=qty,
                        notes=ln.get('notes', ''),
                    )

            log_activity(request, 'إنشاء تحويل مخزون',
                         f"التحويل: {transfer.transfer_number}\nمن: {from_stock.name}\nإلى: {to_stock.name}", 'create')
        except ValueError as exc:   # بند بكمية غير صالحة: لا يُحفظ شيء من التحويل
            return JsonResponse({'success': False, 'message': str(exc)}, status=400)
        return JsonResponse({'success': True, 'id': transfer.id, 'is_inter_branch': transfer.is_inter_branch,
                             'redirect': f'/stocks/transfers/{transfer.id}/'})

    context = {
        'stocks': stocks, 'dest_stocks': dest_stocks, 'multi_branch': multi_branch,
        'own_branch_id': branch.id if branch else None,
        'items': items, 'today': str(timezone.localdate()),
    }
    return render(request, 'stocks/transfer_form.html', context)


@login_required
@require_permission('transfer_stocks')
@_branch_side_only
def transfer_detail(request, pk):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')

    transfer = _get_transfer(request, tenant, pk)
    side = _transfer_side(request, transfer)
    inter = transfer.is_inter_branch
    lines = list(transfer.lines.select_related('item').prefetch_related('batches'))
    return render(request, 'stocks/transfer_detail.html', {
        'transfer': transfer,
        'lines': lines,
        'side': side,
        'from_label': _stock_label(transfer.from_stock, inter),
        'to_label': _stock_label(transfer.to_stock, inter),
        'can_send': transfer.status == 'draft' and side != 'receiver',
        'can_receive': inter and transfer.status == 'in_transit' and side == 'receiver',
        'can_cancel': side != 'receiver' and (
            (inter and transfer.status == 'in_transit') or (not inter and transfer.status == 'confirmed')),
        'can_settle': inter and transfer.shortage_status == 'pending' and side != 'receiver',
        'can_write_off': request.user.has_perm_key('adjust_stocks'),
    })


@login_required
@require_permission('transfer_stocks')
@_branch_side_only
def transfer_confirm_ajax(request, pk):
    """تأكيد تحويل داخل الفرع، أو إرسال تحويل بين فرعين (يصبح «في الطريق»)."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    tenant = _ensure_tenant(request)
    from django.http import Http404
    from .branch_transfer_services import send_branch_transfer
    try:
        transfer = _get_transfer(request, tenant, pk)
        if _transfer_side(request, transfer) == 'receiver':
            return JsonResponse({'success': False, 'message': 'إرسال التحويل من صلاحية الفرع المحوِّل.'}, status=403)
        if transfer.is_inter_branch:
            send_branch_transfer(transfer, request.user)
            log_activity(request, 'إرسال تحويل بين الفروع', f'{transfer.transfer_number}', 'create')
            _notify_transfer(transfer, transfer.to_stock.branch, 'تحويل وارد في الطريق',
                             f'التحويل {transfer.transfer_number} من {transfer.from_stock.name} في الطريق إليكم — '
                             f'اعتمد الكميات الفعلية عند الاستلام.')
            return JsonResponse({'success': True, 'message': 'تم إرسال التحويل — بانتظار اعتماد الفرع المستلِم'})
        confirm_stock_transfer(transfer)
        log_activity(request, 'تأكيد تحويل مخزون', f'{transfer.transfer_number}', 'create')
        return JsonResponse({'success': True, 'message': 'تم تأكيد التحويل بنجاح'})
    except Http404:
        return JsonResponse({'success': False, 'message': 'التحويل غير موجود'}, status=404)
    except StockQuantity.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'التحويل أو الكمية غير موجودة'}, status=404)
    except ValueError as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)


@login_required
@require_permission('transfer_stocks')
@_branch_side_only
def transfer_receive_ajax(request, pk):
    """اعتماد الفرع المستلِم للكميات الفعلية في تحويل بين فرعين."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    tenant = _ensure_tenant(request)
    from django.http import Http404
    from .branch_transfer_services import receive_branch_transfer
    try:
        transfer = _get_transfer(request, tenant, pk)
    except Http404:
        return JsonResponse({'success': False, 'message': 'التحويل غير موجود'}, status=404)
    if _transfer_side(request, transfer) != 'receiver':
        return JsonResponse({'success': False, 'message': 'اعتماد الاستلام من صلاحية الفرع المستلِم فقط.'}, status=403)
    try:
        data = json.loads(request.body or '{}')
    except (json.JSONDecodeError, ValueError):
        data = {}
    received = {}
    for line_id, qty in (data.get('lines') or {}).items():
        try:
            received[int(line_id)] = Decimal(str(qty))
        except (ValueError, InvalidOperation):
            return JsonResponse({'success': False, 'message': 'كمية غير صالحة.'}, status=400)
    try:
        transfer = receive_branch_transfer(transfer, received, request.user)
    except ValueError as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)
    log_activity(request, 'اعتماد استلام تحويل بين الفروع', f'{transfer.transfer_number}', 'update')
    sender = transfer.from_stock.branch
    if transfer.shortage_status == 'pending':
        _notify_transfer(transfer, sender, 'ناقص في استلام تحويل',
                         f'وصل التحويل {transfer.transfer_number} إلى {transfer.to_stock.name} بكمية أقل من المرسلة — الناقص بانتظار تسويتكم.')
    elif transfer.has_difference:
        _notify_transfer(transfer, sender, 'زيادة في استلام تحويل',
                         f'وصل التحويل {transfer.transfer_number} إلى {transfer.to_stock.name} بكمية أكبر من المرسلة — خُصمت الزيادة من مخزنكم.')
    else:
        _notify_transfer(transfer, sender, 'تم استلام التحويل',
                         f'اعتمد {transfer.to_stock.name} استلام التحويل {transfer.transfer_number} كاملاً.')
    return JsonResponse({'success': True, 'message': 'تم اعتماد الاستلام'})


@login_required
@require_permission('transfer_stocks')
@_branch_side_only
def transfer_settle_ajax(request, pk):
    """تسوية الناقص: restock (إرجاع لمخزن الفرع المحوِّل) أو write_off (تالف عليه)."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    tenant = _ensure_tenant(request)
    from django.http import Http404
    from .branch_transfer_services import settle_branch_transfer_shortage
    try:
        transfer = _get_transfer(request, tenant, pk)
    except Http404:
        return JsonResponse({'success': False, 'message': 'التحويل غير موجود'}, status=404)
    if _transfer_side(request, transfer) == 'receiver':
        return JsonResponse({'success': False, 'message': 'تسوية الناقص من صلاحية الفرع المحوِّل.'}, status=403)
    try:
        data = json.loads(request.body or '{}')
    except (json.JSONDecodeError, ValueError):
        data = {}
    action = data.get('action')
    if action == 'write_off' and not request.user.has_perm_key('adjust_stocks'):
        return JsonResponse({'success': False, 'message': 'شطب الناقص تالفاً يحتاج صلاحية تسوية المخزون.'}, status=403)
    try:
        transfer = settle_branch_transfer_shortage(transfer, action, request.user)
    except ValueError as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)
    label = 'شطب الناقص تالفاً' if action == 'write_off' else 'إرجاع الناقص للمخزن'
    log_activity(request, f'تسوية ناقص تحويل — {label}', f'{transfer.transfer_number}', 'update')
    return JsonResponse({'success': True, 'message': f'تمت التسوية: {label}'})


@login_required
@require_permission('transfer_stocks')
@_branch_side_only
def transfer_cancel_ajax(request, pk):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    tenant = _ensure_tenant(request)
    from django.http import Http404
    from .branch_transfer_services import cancel_branch_transfer
    try:
        transfer = _get_transfer(request, tenant, pk)
        if _transfer_side(request, transfer) == 'receiver':
            return JsonResponse({'success': False, 'message': 'إلغاء التحويل من صلاحية الفرع المحوِّل.'}, status=403)
        if transfer.is_inter_branch:
            was_in_transit = transfer.status == 'in_transit'
            cancel_branch_transfer(transfer, request.user)
            if was_in_transit:
                _notify_transfer(transfer, transfer.to_stock.branch, 'أُلغي تحويل وارد',
                                 f'ألغى {transfer.from_stock.name} التحويل {transfer.transfer_number} الذي كان في الطريق إليكم.')
        else:
            cancel_stock_transfer(transfer)
        log_activity(request, 'إلغاء تحويل مخزون', f'{transfer.transfer_number}', 'delete')
        return JsonResponse({'success': True, 'message': 'تم إلغاء التحويل'})
    except Http404:
        return JsonResponse({'success': False, 'message': 'التحويل غير موجود'}, status=404)
    except StockQuantity.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'التحويل غير موجود'}, status=404)
    except ValueError as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)


@login_required
@require_permission('transfer_stocks')
@_branch_side_only
def transfer_delete_draft_ajax(request, pk):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    tenant = _ensure_tenant(request)
    transfer = _transfers_qs(request, tenant).select_related('from_stock', 'to_stock').filter(pk=pk, status='draft').first()
    if transfer is None:
        return JsonResponse({'success': False, 'message': 'المسودة غير موجودة'}, status=404)
    enforce_branch_ownership(request, transfer, field=['from_stock__branch', 'to_stock__branch'])
    if _transfer_side(request, transfer) == 'receiver':
        return JsonResponse({'success': False, 'message': 'المسودة غير موجودة'}, status=404)
    transfer.delete()
    return JsonResponse({'success': True})


@login_required
@require_permission('transfer_stocks')
@_branch_side_only
def transfer_items_api(request):
    """Returns available quantity for items in a given stock."""
    tenant = _ensure_tenant(request)
    if not tenant:
        return JsonResponse({'error': 'no tenant'}, status=400)

    stock_id = request.GET.get('stock_id')
    search   = request.GET.get('q', '').strip()

    from apps.items.models import Item, ItemUnit
    qs = Item.objects.for_tenant(tenant).filter(
        is_active=True, item_type__in=['product', 'material']
    )
    if search:
        qs = qs.filter(Q(name__icontains=search) | Q(sku__icontains=search))

    qs = list(qs.prefetch_related('item_units').order_by('name')[:60])

    item_ids = [i.id for i in qs]

    qty_map = {}
    if stock_id and item_ids:
        sq_qs = StockQuantity.objects.filter(
            tenant=tenant, stock_id=stock_id, item_id__in=item_ids
        )
        sq_qs = filter_by_branch_via(sq_qs, getattr(request, 'branch', None), field='stock__branch')
        for sq in sq_qs.values('item_id', 'quantity', 'reserved_quantity'):
            avail = float((sq['quantity'] or 0) - (sq['reserved_quantity'] or 0))
            qty_map[sq['item_id']] = avail

    def _base_unit_name(item):
        units = list(item.item_units.order_by('factor'))
        if units:
            return units[0].name
        return item.base_unit_name

    data = []
    for item in qs:
        iu_list = list(item.item_units.order_by('factor'))
        units = [{'id': u.id, 'name': u.name, 'factor': str(u.factor)} for u in iu_list]
        data.append({
            'id': item.id,
            'name': item.name,
            'sku': item.sku or '',
            'unit': _base_unit_name(item),
            'units': units,
            'available_qty': qty_map.get(item.id, 0),
        })

    return JsonResponse({'items': data})


# ============================================================
# جرد المخزون (Stocktake)
# ============================================================

@login_required
@require_permission('adjust_stocks')
def stocktake_list(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')

    branch = getattr(request, 'branch', None)
    qs = filter_by_branch_via(Stocktake.objects.for_tenant(tenant), branch, field='stock__branch')
    stats = {
        'total':     qs.count(),
        'draft':     qs.filter(status='draft').count(),
        'confirmed': qs.filter(status='confirmed').count(),
        'cancelled': qs.filter(status='cancelled').count(),
    }
    stocks = Stock.objects.for_tenant(tenant).for_branch(branch).filter(is_active=True)
    return render(request, 'stocks/stocktake_list.html', {'stats': stats, 'stocks': stocks})


@login_required
@require_permission('adjust_stocks')
def stocktake_table_api(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return JsonResponse({'error': 'no tenant'}, status=400)

    draw     = int(request.GET.get('draw', 1))
    start    = int(request.GET.get('start', 0))
    length   = int(request.GET.get('length', 25))
    search   = request.GET.get('search[value]', '').strip()
    status_f = request.GET.get('status', '').strip()
    stock_f  = request.GET.get('stock_id', '').strip()

    qs = Stocktake.objects.for_tenant(tenant).select_related('stock')
    qs = filter_by_branch_via(qs, getattr(request, 'branch', None), field='stock__branch')
    total = qs.count()

    if status_f:
        qs = qs.filter(status=status_f)
    if stock_f:
        qs = qs.filter(stock_id=stock_f)
    if search:
        qs = qs.filter(
            Q(stocktake_number__icontains=search) | Q(stock__name__icontains=search)
        )

    filtered = qs.count()
    qs = qs.order_by('-id')[start:start + length]

    STATUS_LABELS = {'draft': 'جاري الجرد', 'confirmed': 'مكتمل', 'cancelled': 'ملغي'}
    STATUS_COLORS = {'draft': 'warning', 'confirmed': 'success', 'cancelled': 'danger'}

    rows = []
    for t in qs:
        badge = (
            f'<span class="badge bg-{STATUS_COLORS.get(t.status,"secondary")}">'
            f'{STATUS_LABELS.get(t.status, t.status)}</span>'
        )
        rows.append({
            'DT_RowId': f'row_{t.id}',
            'stocktake_number': t.stocktake_number,
            'stocktake_date': str(t.stocktake_date),
            'stock': t.stock.name,
            'total_lines': t.lines.count(),
            'status_badge': badge,
            'status': t.status,
            'id': t.id,
        })

    return JsonResponse({'draw': draw, 'recordsTotal': total, 'recordsFiltered': filtered, 'data': rows})


@login_required
@require_permission('adjust_stocks')
def stocktake_create(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')

    stocks = Stock.objects.for_tenant(tenant).for_branch(getattr(request, 'branch', None)).filter(is_active=True)

    if request.method == 'POST':
        try:
            data = json.loads(request.body)
        except (json.JSONDecodeError, ValueError):
            data = request.POST.dict()

        stock_id = data.get('stock_id')
        tdate    = data.get('stocktake_date') or str(timezone.localdate())
        notes    = data.get('notes', '')

        if not stock_id:
            return JsonResponse({'success': False, 'errors': {'stock_id': ['المخزن مطلوب']}}, status=400)

        try:
            stock = Stock.objects.for_tenant(tenant).get(pk=stock_id)
        except Stock.DoesNotExist:
            return JsonResponse({'success': False, 'message': 'المخزن غير موجود'}, status=400)

        with transaction.atomic():
            stocktake = Stocktake.objects.create(
                tenant=tenant, stock=stock,
                stocktake_date=tdate, notes=notes,
            )
            # Pre-populate lines with all items that have stock in this warehouse
            sq_qs = StockQuantity.objects.filter(
                tenant=tenant, stock=stock
            ).select_related('item').exclude(item__item_type='service')

            lines_to_create = []
            for sq in sq_qs:
                lines_to_create.append(StocktakeLine(
                    tenant=tenant,
                    stocktake=stocktake,
                    item=sq.item,
                    system_quantity=sq.quantity,
                    counted_quantity=sq.quantity,
                ))
            StocktakeLine.objects.bulk_create(lines_to_create)

        log_activity(request, 'إنشاء جرد مخزون',
                     f"الجرد: {stocktake.stocktake_number}\nالمخزن: {stock.name}\nعدد الأصناف: {len(lines_to_create)}", 'create')
        return JsonResponse({'success': True, 'id': stocktake.id,
                             'redirect': f'/stocks/stocktakes/{stocktake.id}/'})

    context = {'stocks': stocks, 'today': str(timezone.localdate())}
    return render(request, 'stocks/stocktake_form.html', context)


@login_required
@require_permission('adjust_stocks')
def stocktake_detail(request, pk):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')

    try:
        stocktake = (
            Stocktake.objects.for_tenant(tenant)
            .select_related('stock')
            .prefetch_related('lines__item__item_units')
            .get(pk=pk)
        )
    except Stocktake.DoesNotExist:
        from django.http import Http404
        raise Http404
    enforce_branch_ownership(request, stocktake, field='stock__branch')

    return render(request, 'stocks/stocktake_detail.html', {'stocktake': stocktake})


@login_required
@require_permission('adjust_stocks')
def stocktake_save_counts_ajax(request, pk):
    """Save counted quantities without confirming."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    tenant = _ensure_tenant(request)
    try:
        stocktake = Stocktake.objects.for_tenant(tenant).select_related('stock').get(pk=pk, status='draft')
    except Stocktake.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'الجرد غير موجود أو مؤكد بالفعل'}, status=404)
    enforce_branch_ownership(request, stocktake, field='stock__branch')

    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({'success': False, 'message': 'بيانات غير صالحة'}, status=400)

    counts = data.get('counts', {})  # {line_id: counted_qty}
    if not isinstance(counts, dict):
        return JsonResponse({'success': False, 'message': 'بيانات غير صالحة'}, status=400)
    # KT-25: التحقق عند الحفظ لا عند التأكيد وحده — كان العدّ السالب يُقبل، والنص يُتجاهل بصمت، و1e20 يعطي 500
    from apps.core.numbers import MAX_BASE_QUANTITY
    lines = {ln.pk: ln for ln in StocktakeLine.objects.filter(stocktake=stocktake).select_related('item')}
    parsed = {}
    for line_id, qty_val in counts.items():
        try:
            line = lines[int(line_id)]
        except (KeyError, TypeError, ValueError):
            return JsonResponse({'success': False, 'message': 'أحد بنود الجرد غير موجود.'}, status=400)
        try:
            qty = Decimal(str(qty_val).strip())
        except (InvalidOperation, ValueError):
            qty = None
        if qty is None or not qty.is_finite():
            return JsonResponse({'success': False, 'message': f'الكمية المعدودة لـ«{line.item.name}» ليست رقماً صالحاً.'}, status=400)
        if qty < 0:
            return JsonResponse({'success': False, 'message': f'الكمية المعدودة لـ«{line.item.name}» لا يمكن أن تكون سالبة.'}, status=400)
        if qty > MAX_BASE_QUANTITY:
            return JsonResponse({'success': False, 'message': f'الكمية المعدودة لـ«{line.item.name}» أكبر من الحد الذي يقبله النظام.'}, status=400)
        parsed[line.pk] = qty
    with transaction.atomic():
        for line_pk, qty in parsed.items():
            StocktakeLine.objects.filter(pk=line_pk, stocktake=stocktake).update(counted_quantity=qty)

    return JsonResponse({'success': True})


@login_required
@require_permission('adjust_stocks')
def stocktake_confirm_ajax(request, pk):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    tenant = _ensure_tenant(request)
    try:
        stocktake = Stocktake.objects.for_tenant(tenant).select_related('stock').get(pk=pk)
        enforce_branch_ownership(request, stocktake, field='stock__branch')
        confirm_stocktake(stocktake)
        shortages = [
            (ln.item.name, ln.system_quantity - ln.counted_quantity)
            for ln in stocktake.lines.select_related('item')
            if ln.counted_quantity < ln.system_quantity and getattr(ln.item, 'item_type', None) != 'service'
        ]
        if shortages:
            shown = '؛ '.join(f'{n}: نقص {_qty_text(q)}' for n, q in shortages[:5])
            more = f' و{len(shortages) - 5} أصناف أخرى' if len(shortages) > 5 else ''
            publish_simple(request, 'stock.stocktake_shortage', 'أكّد جرداً بنقص في المخزن',
                           f'{stocktake.stock.name} / {stocktake.stocktake_number}', extra=shown + more,
                           before={n: '' for n, _ in shortages[:20]}, after={n: f'-{_qty_text(q)}' for n, q in shortages[:20]})
        return JsonResponse({'success': True, 'message': 'تم تأكيد الجرد وتطبيق التعديلات'})
    except Stocktake.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'الجرد غير موجود'}, status=404)
    except ValueError as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)


@login_required
@require_permission('adjust_stocks')
def stocktake_cancel_ajax(request, pk):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    tenant = _ensure_tenant(request)
    try:
        stocktake = Stocktake.objects.for_tenant(tenant).select_related('stock').get(pk=pk)
        enforce_branch_ownership(request, stocktake, field='stock__branch')
        if stocktake.status == 'confirmed':
            return JsonResponse({'success': False, 'message': 'لا يمكن إلغاء جرد مؤكد'}, status=400)
        stocktake.status = 'cancelled'
        stocktake.save(update_fields=['status', 'updated_at'])
        return JsonResponse({'success': True})
    except Stocktake.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'الجرد غير موجود'}, status=404)


# ============================================================
# STOCK DESTRUCTION — سجلات إتلاف المخزون
# ============================================================

@login_required
@require_permission('view_stock_destructions')
def destruction_list(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')

    branch = getattr(request, 'branch', None)
    qs = filter_by_branch_via(StockDestruction.objects.for_tenant(tenant), branch, field='stock__branch')
    stats = {
        'total':     qs.count(),
        'draft':     qs.filter(status='draft').count(),
        'confirmed': qs.filter(status='confirmed').count(),
        'cancelled': qs.filter(status='cancelled').count(),
    }
    stocks = Stock.objects.for_tenant(tenant).for_branch(branch).filter(is_active=True)
    return render(request, 'stocks/destruction_list.html', {'stats': stats, 'stocks': stocks})


@login_required
@require_permission('view_stock_destructions')
def destruction_table_api(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return JsonResponse({'error': 'no tenant'}, status=400)

    draw     = int(request.GET.get('draw', 1))
    start    = int(request.GET.get('start', 0))
    length   = int(request.GET.get('length', 25))
    search   = request.GET.get('search[value]', '').strip()
    status_f = request.GET.get('status', '').strip()

    qs = StockDestruction.objects.for_tenant(tenant).select_related('stock')
    qs = filter_by_branch_via(qs, getattr(request, 'branch', None), field='stock__branch')
    total = qs.count()

    if status_f:
        qs = qs.filter(status=status_f)
    if search:
        qs = qs.filter(Q(destruction_number__icontains=search) | Q(stock__name__icontains=search))

    filtered = qs.count()
    qs = qs.order_by('-id')[start:start + length]

    STATUS_LABELS = {'draft': 'مسودة', 'confirmed': 'مؤكد', 'cancelled': 'ملغي'}
    STATUS_COLORS = {'draft': 'warning', 'confirmed': 'success', 'cancelled': 'danger'}

    rows = []
    for d in qs:
        badge = (
            f'<span class="badge bg-{STATUS_COLORS.get(d.status,"secondary")}">'
            f'{STATUS_LABELS.get(d.status, d.status)}</span>'
        )
        rows.append({
            'id': d.id,
            'destruction_number': d.destruction_number,
            'destruction_date': str(d.destruction_date),
            'stock': d.stock.name,
            'reason': d.get_reason_display(),
            'total_lines': d.lines.count(),
            'status_badge': badge,
            'status': d.status,
        })

    return JsonResponse({'draw': draw, 'recordsTotal': total, 'recordsFiltered': filtered, 'data': rows})


@login_required
@require_permission('add_stock_destructions')
def destruction_create(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')

    stocks = Stock.objects.for_tenant(tenant).for_branch(getattr(request, 'branch', None)).filter(is_active=True)

    if request.method == 'POST':
        try:
            data = json.loads(request.body)
        except (json.JSONDecodeError, ValueError):
            data = request.POST.dict()

        stock_id = data.get('stock_id')
        ddate    = data.get('destruction_date') or str(timezone.localdate())
        reason   = data.get('reason') or 'expired'
        witness  = data.get('witness_name', '')
        ref      = data.get('reference_number', '')
        notes    = data.get('notes', '')

        if not stock_id:
            return JsonResponse({'success': False, 'errors': {'stock_id': ['المخزن مطلوب']}}, status=400)
        try:
            stock = Stock.objects.for_tenant(tenant).get(pk=stock_id)
        except Stock.DoesNotExist:
            return JsonResponse({'success': False, 'message': 'المخزن غير موجود'}, status=400)

        destruction = StockDestruction.objects.create(
            tenant=tenant, stock=stock, destruction_date=ddate, reason=reason,
            witness_name=witness, reference_number=ref, notes=notes,
            created_by=request.user, updated_by=request.user,
        )
        log_activity(request, 'إنشاء سجل إتلاف', f"{destruction.destruction_number} — {stock.name}", 'create')
        return JsonResponse({'success': True, 'id': destruction.id,
                             'redirect': f'/stocks/destructions/{destruction.id}/'})

    context = {'stocks': stocks, 'today': str(timezone.localdate()), 'reasons': StockDestruction.REASON_CHOICES}
    return render(request, 'stocks/destruction_form.html', context)


@login_required
@require_permission('view_stock_destructions')
def destruction_detail(request, pk):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    try:
        destruction = (
            StockDestruction.objects.for_tenant(tenant)
            .select_related('stock')
            .prefetch_related('lines__item', 'lines__batch')
            .get(pk=pk)
        )
    except StockDestruction.DoesNotExist:
        from django.http import Http404
        raise Http404
    enforce_branch_ownership(request, destruction, field='stock__branch')
    return render(request, 'stocks/destruction_detail.html', {'destruction': destruction, 'tenant': tenant})


@login_required
@require_permission('view_stock_destructions')
def destruction_item_batches_api(request):
    """يُعيد دفعات صنف معيّن في مخزن معيّن — لاختيار الدفعة وقت إضافة بند إتلاف."""
    tenant = _ensure_tenant(request)
    if not tenant:
        return JsonResponse({'success': False, 'message': 'لا يوجد نشاط تجاري'}, status=400)

    item_id = request.GET.get('item_id')
    stock_id = request.GET.get('stock_id')
    if not item_id or not stock_id:
        return JsonResponse({'success': True, 'batches': []})

    from apps.items.models import ItemBatch
    batches = ItemBatch.objects.filter(
        tenant=tenant, item_id=item_id, stock_id=stock_id
    ).order_by('expiry_date')

    return JsonResponse({'success': True, 'batches': [
        {
            'id': b.id, 'batch_number': b.batch_number or 'بدون رقم',
            'expiry_date': b.expiry_date.isoformat() if b.expiry_date else None,
            'quantity_remaining': str(b.quantity_remaining), 'is_expired': b.is_expired,
        }
        for b in batches
    ]})


@login_required
@require_permission('add_stock_destructions')
def destruction_add_line_ajax(request, pk):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    tenant = _ensure_tenant(request)
    try:
        destruction = StockDestruction.objects.for_tenant(tenant).select_related('stock').get(pk=pk, status='draft')
    except StockDestruction.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'السجل غير موجود أو مؤكد بالفعل'}, status=404)
    enforce_branch_ownership(request, destruction, field='stock__branch')

    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({'success': False, 'message': 'بيانات غير صالحة'}, status=400)

    from apps.items.models import Item, ItemBatch

    item_id = data.get('item_id')
    batch_id = data.get('batch_id') or None
    notes = data.get('notes', '')
    try:
        quantity = Decimal(str(data.get('quantity')))
        if not quantity.is_finite() or quantity <= 0:
            raise InvalidOperation
    except (InvalidOperation, TypeError, ValueError):
        return JsonResponse({'success': False, 'message': 'الكمية غير صالحة'}, status=400)

    try:
        item = Item.objects.for_tenant(tenant).get(pk=item_id)
    except (Item.DoesNotExist, TypeError, ValueError):
        return JsonResponse({'success': False, 'message': 'الصنف غير موجود'}, status=400)

    # KT-25: لا يُتلف أكثر من المتاح — كان يُقبل في المسودة (9999 والمتاح 50) ولا يُرفض إلا عند التأكيد
    from django.db.models import Sum as _Sum
    available = (StockQuantity.objects.filter(tenant=tenant, stock=destruction.stock, item=item)
                 .values_list('quantity', flat=True).first()) or Decimal('0')
    already = (StockDestructionLine.objects.filter(destruction=destruction, item=item)
               .aggregate(total=_Sum('quantity'))['total']) or Decimal('0')
    if quantity + already > available:
        return JsonResponse({'success': False, 'message': (
            f'الكمية أكبر من المتاح من «{item.name}» في المخزن ({available.normalize():f}'
            + (f'، منها {already.normalize():f} في بنود هذا الإتلاف' if already else '') + ').')}, status=400)

    batch = None
    batch_number_snapshot = ''
    expiry_date_snapshot = None
    if batch_id:
        try:
            batch = ItemBatch.objects.get(tenant=tenant, pk=batch_id, item=item, stock=destruction.stock)
            batch_number_snapshot = batch.batch_number
            expiry_date_snapshot = batch.expiry_date
        except ItemBatch.DoesNotExist:
            batch = None

    line = StockDestructionLine.objects.create(
        tenant=tenant, destruction=destruction, item=item, batch=batch,
        batch_number_snapshot=batch_number_snapshot, expiry_date_snapshot=expiry_date_snapshot,
        quantity=quantity, unit_cost_snapshot=item.cost_price or Decimal('0'), notes=notes,
    )
    return JsonResponse({'success': True, 'line': {
        'id': line.id, 'item_name': item.name, 'batch_number': batch_number_snapshot or '—',
        'expiry_date': expiry_date_snapshot.isoformat() if expiry_date_snapshot else None,
        'quantity': str(line.quantity),
        **({'unit_cost': str(line.unit_cost_snapshot)} if can_view_cost(request.user) else {}),
        'notes': line.notes,
    }})


@login_required
@require_permission('add_stock_destructions')
def destruction_remove_line_ajax(request, pk, line_id):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    tenant = _ensure_tenant(request)
    try:
        destruction = StockDestruction.objects.for_tenant(tenant).select_related('stock').get(pk=pk, status='draft')
    except StockDestruction.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'السجل غير موجود أو مؤكد بالفعل'}, status=404)
    enforce_branch_ownership(request, destruction, field='stock__branch')

    StockDestructionLine.objects.filter(tenant=tenant, destruction=destruction, pk=line_id).delete()
    return JsonResponse({'success': True})


@login_required
@require_permission('confirm_stock_destructions')
def destruction_confirm_ajax(request, pk):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    tenant = _ensure_tenant(request)
    try:
        destruction = StockDestruction.objects.for_tenant(tenant).select_related('stock').get(pk=pk)
        enforce_branch_ownership(request, destruction, field='stock__branch')
        confirm_stock_destruction(destruction, request.user)
        log_activity(request, 'تأكيد سجل إتلاف', destruction.destruction_number, 'update')
        publish_simple(request, 'stock.destruction', 'أكّد إتلاف مخزون في المخزن',
                       f'{destruction.stock.name} / {destruction.destruction_number}')
        return JsonResponse({'success': True, 'message': 'تم تأكيد الإتلاف وتطبيقه على المخزون'})
    except StockDestruction.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'السجل غير موجود'}, status=404)
    except ValueError as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)


@login_required
@require_permission('cancel_stock_destructions')
def destruction_cancel_ajax(request, pk):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    tenant = _ensure_tenant(request)
    try:
        destruction = StockDestruction.objects.for_tenant(tenant).select_related('stock').get(pk=pk)
        enforce_branch_ownership(request, destruction, field='stock__branch')
        cancel_stock_destruction(destruction)
        log_activity(request, 'إلغاء سجل إتلاف', destruction.destruction_number, 'delete')
        return JsonResponse({'success': True})
    except StockDestruction.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'السجل غير موجود'}, status=404)
    except ValueError as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)


# ============================================================
# MANUFACTURING ORDERS — أوامر التصنيع
# ============================================================

@login_required
@require_permission('view_stocks')
def manufacturing_list(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')
    qs = filter_by_branch_via(
        ManufacturingOrder.objects.filter(tenant=tenant), getattr(request, 'branch', None), field='stock__branch'
    )
    stats = {
        'total': qs.count(),
        'draft': qs.filter(status='draft').count(),
        'confirmed': qs.filter(status='confirmed').count(),
        'cancelled': qs.filter(status='cancelled').count(),
    }
    return render(request, 'stocks/manufacturing_list.html', {'stats': stats})


@login_required
@require_permission('view_stocks')
def manufacturing_table_api(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return JsonResponse({'success': False, 'message': 'لا يوجد نشاط تجاري'}, status=400)

    draw = int(request.GET.get('draw', 1))
    start = int(request.GET.get('start', 0))
    length = int(request.GET.get('length', 25))
    search_value = request.GET.get('search[value]', '').strip()
    status_filter = request.GET.get('status', '').strip()

    qs = ManufacturingOrder.objects.filter(tenant=tenant).select_related('recipe__item', 'stock')
    qs = filter_by_branch_via(qs, getattr(request, 'branch', None), field='stock__branch')
    records_total = qs.count()

    if status_filter:
        qs = qs.filter(status=status_filter)

    if search_value:
        qs = qs.filter(
            Q(order_number__icontains=search_value) |
            Q(recipe__item__name__icontains=search_value)
        )

    records_filtered = qs.count()
    qs = qs.order_by('-id')[start:start + length]

    data = [
        {
            'id': o.id,
            'order_number': o.order_number,
            'item_name': o.recipe.item.name,
            'stock_name': o.stock.name,
            'quantity': str(o.quantity),
            'order_date': o.order_date.strftime('%Y-%m-%d'),
            'status': o.status,
            'status_display': o.get_status_display(),
            'cost': str(o.cost),
        }
        for o in qs
    ]
    if not can_view_cost(request.user):
        data = [{k: v for k, v in row.items() if k != 'cost'} for row in data]
    return JsonResponse({'draw': draw, 'recordsTotal': records_total, 'recordsFiltered': records_filtered, 'data': data})


@login_required
@require_permission('add_stocks')
def manufacturing_create(request):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')

    if request.method == 'POST':
        import json as _json
        try:
            payload = _json.loads(request.body)
        except Exception:
            payload = request.POST.dict()

        from apps.items.models import BOMRecipe
        try:
            recipe = BOMRecipe.objects.get(pk=payload.get('recipe_id'), tenant=tenant)
            stock = Stock.objects.get(pk=payload.get('stock_id'), tenant=tenant)
            from datetime import datetime as _dt
            order_date = _dt.strptime(payload.get('order_date', ''), '%Y-%m-%d').date()
            quantity = Decimal(str(payload.get('quantity', '1')))
        except Exception as e:
            return JsonResponse({'success': False, 'message': public_error(e, 'بيانات غير صالحة: تأكد من القيم المدخلة.')}, status=400)
        from apps.core.numbers import MAX_BASE_QUANTITY
        if not quantity.is_finite() or quantity <= 0 or quantity > MAX_BASE_QUANTITY:
            return JsonResponse({'success': False, 'message': 'كمية أمر التصنيع يجب أن تكون رقماً أكبر من الصفر وضمن الحد.'}, status=400)

        order = ManufacturingOrder.objects.create(
            tenant=tenant,
            recipe=recipe,
            stock=stock,
            quantity=quantity,
            order_date=order_date,
            notes=payload.get('notes', ''),
            created_by=request.user,
            updated_by=request.user,
        )
        log_activity(request, 'إنشاء أمر تصنيع',
                     f"الأمر: {order.order_number}\nالمنتج: {recipe.item.name}\nالكمية: {quantity}\nالمخزن: {stock.name}", 'create')
        return JsonResponse({'success': True, 'id': order.id, 'order_number': order.order_number})

    from apps.items.models import BOMRecipe
    recipes = BOMRecipe.objects.filter(tenant=tenant, is_active=True).select_related('item')
    stocks = Stock.objects.filter(tenant=tenant, is_active=True).for_branch(getattr(request, 'branch', None))
    return render(request, 'stocks/manufacturing_form.html', {
        'recipes': recipes,
        'stocks': stocks,
        'today': timezone.localdate().strftime('%Y-%m-%d'),
    })


@login_required
@require_permission('view_stocks')
def manufacturing_detail(request, pk):
    tenant = _ensure_tenant(request)
    if not tenant:
        return redirect('core:no_tenant')

    from django.shortcuts import get_object_or_404
    from django.db.models import F, ExpressionWrapper, DecimalField as DBDecimalField
    order = get_object_or_404(ManufacturingOrder.objects.select_related('stock'), pk=pk, tenant=tenant)
    enforce_branch_ownership(request, order, field='stock__branch')
    lines = order.recipe.lines.select_related('component', 'unit').annotate(
        total_qty=ExpressionWrapper(
            F('quantity') * order.quantity,
            output_field=DBDecimalField(max_digits=16, decimal_places=4)
        ),
        total_cost=ExpressionWrapper(
            F('quantity') * order.quantity * F('component__cost_price'),
            output_field=DBDecimalField(max_digits=16, decimal_places=4)
        )
    )
    return render(request, 'stocks/manufacturing_detail.html', {'order': order, 'lines': lines})


@login_required
@require_permission('add_stocks')
def manufacturing_confirm_ajax(request, pk):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    tenant = _ensure_tenant(request)
    try:
        order = ManufacturingOrder.objects.select_related('stock').get(pk=pk, tenant=tenant)
        enforce_branch_ownership(request, order, field='stock__branch')
        confirm_manufacturing_order(order)
        return JsonResponse({'success': True, 'message': 'تم تأكيد أمر التصنيع بنجاح'})
    except ManufacturingOrder.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'الأمر غير موجود'}, status=404)
    except ValueError as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)
    except Exception as e:
        return JsonResponse({'success': False, 'message': public_error(e)}, status=500)


@login_required
@require_permission('add_stocks')
def manufacturing_cancel_ajax(request, pk):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    tenant = _ensure_tenant(request)
    try:
        order = ManufacturingOrder.objects.select_related('stock').get(pk=pk, tenant=tenant)
        enforce_branch_ownership(request, order, field='stock__branch')
        cancel_manufacturing_order(order)
        return JsonResponse({'success': True, 'message': 'تم إلغاء أمر التصنيع'})
    except ManufacturingOrder.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'الأمر غير موجود'}, status=404)
    except ValueError as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=400)
    except Exception as e:
        return JsonResponse({'success': False, 'message': public_error(e)}, status=500)


@login_required
@require_permission('add_stocks')
def manufacturing_delete_ajax(request, pk):
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    tenant = _ensure_tenant(request)
    try:
        order = ManufacturingOrder.objects.select_related('stock').get(pk=pk, tenant=tenant)
        enforce_branch_ownership(request, order, field='stock__branch')
        if order.status != 'draft':
            return JsonResponse({'success': False, 'message': 'لا يمكن حذف إلا المسودات'}, status=400)
        order.delete()
        return JsonResponse({'success': True, 'message': 'تم حذف الأمر'})
    except ManufacturingOrder.DoesNotExist:
        return JsonResponse({'success': False, 'message': 'الأمر غير موجود'}, status=404)
