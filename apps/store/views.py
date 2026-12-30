"""
Store Views
===========
Public  (no login):  storefront, cart ops, checkout, order_confirm
Manage  (login req): settings, orders list, order detail/approve/reject
"""
from django.http import HttpResponseBadRequest
from django.utils.html import escape
import re
from django.templatetags.static import static
from apps.core.errors import public_error  # رسائل خطأ بلا نص تقني (KT-11)
import json
from decimal import Decimal, InvalidOperation
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST
from django.contrib import messages
from django.db.models import F, Q

from .models import BranchStoreSettings, OnlineOrder, StoreSettings
from apps.accounts.decorators import require_permission, branch_scope_exempt
from apps.core.utils import enforce_branch_ownership
from .services import (
    approve_order, available_quantities, cart_add, cart_clear, cart_remove, cart_shortages,
    cart_update, get_cart, get_cart_items, place_order, reject_order, shortage_message,
    store_stock, validate_prescription_file,
)


# ══════════════════════════════════════════════════════════════
# PUBLIC — helpers
# ══════════════════════════════════════════════════════════════


# ── قيم يكتبها مدير المتجر وتُطبع في صفحات HTML مبنية بالنص (اختبار خطاب: حقن سكربت في صفحة المتجر العامة) ──
_HEX_COLOR = re.compile(r'^#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?$')
DEFAULT_ACCENT = '#c9840f'


def safe_accent_color(value):
    """لون بصيغة #RGB أو #RRGGBB فقط؛ غير ذلك ⇒ اللون الافتراضي (القيمة تُكتب داخل <style>)."""
    value = (value or '').strip()
    return value if _HEX_COLOR.match(value) else DEFAULT_ACCENT


def whatsapp_digits(value):
    """رقم واتساب أرقاماً فقط (يُكتب داخل رابط href)."""
    return re.sub(r'\D', '', value or '')

def _is_multi_branch(store):
    return getattr(store.tenant, 'version_type', '') == 'multi_branch'


def _get_store(slug: str, require_enabled: bool = True):
    """Return store or render 'store unavailable' response."""
    store = get_object_or_404(StoreSettings, slug=slug)
    # نسخة المؤسسات: التفعيل لكل فرع (يُفحص بعد اختيار الفرع، راجع _store_branches)
    if require_enabled and not store.is_enabled and not _is_multi_branch(store):
        from django.template.loader import render_to_string
        from django.http import HttpResponse
        # Return a sentinel so callers can short-circuit
        store._disabled = True
    return store


def _store_closed_response(store, status, other_branches=(), branch=None):
    from django.http import HttpResponse
    if branch is not None:      # نسخة المؤسسات: صفحة بنفس تصميم اختيار الفرع مع الفروع البديلة
        from django.template.loader import render_to_string
        return HttpResponse(render_to_string('store/branch_closed.html', {
            'store': store, 'branch': branch, 'status': status, 'other_cards': other_branches}))
    # Only show next-open chip in auto mode (schedule-based), not when manually forced closed
    next_open_html = ''
    if status.get('next_open') and not status.get('override'):
        next_open_html = f'<p class="next"><i class="fas fa-clock"></i> {escape(status["next_open"])}</p>'
    wa_html = (
        f'<a href="https://wa.me/{whatsapp_digits(store.whatsapp)}" class="wa-link">'
        f'<i class="fab fa-whatsapp"></i> تواصل معنا</a>'
        if store.whatsapp else ''
    )
    label = 'مغلق'
    html = f"""<!DOCTYPE html><html lang="ar" dir="rtl">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(store.display_name)}</title>
<link href="{static("vendor/fonts/cairo.css")}" rel="stylesheet">
<link rel="stylesheet" href="{static("vendor/fontawesome-6.4.0/css/all.min.css")}">
<style>
:root{{--brand:{safe_accent_color(store.accent_color)};}}
*{{box-sizing:border-box;margin:0;padding:0;}}
body{{font-family:'Cairo','Segoe UI',sans-serif;background:#0f172a;color:#fff;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:2rem;}}
.box{{text-align:center;max-width:380px;}}
.store-icon{{font-size:3.5rem;margin-bottom:1.5rem;line-height:1;}}
h2{{font-size:1.55rem;font-weight:900;margin-bottom:.6rem;letter-spacing:-.01em;}}
.badge-closed{{display:inline-flex;align-items:center;gap:.5rem;background:rgba(248,113,113,.12);border:1px solid rgba(248,113,113,.28);color:#fca5a5;border-radius:30px;padding:.42rem 1.1rem;font-size:.8rem;font-weight:700;margin-bottom:1.5rem;}}
.next{{display:inline-flex;align-items:center;gap:.5rem;color:#fbbf24;font-size:.85rem;font-weight:600;background:rgba(251,191,36,.1);border:1px solid rgba(251,191,36,.25);border-radius:10px;padding:.5rem 1rem;margin-bottom:1.5rem;}}
.wa-link{{display:inline-flex;align-items:center;gap:.45rem;color:#4ade80;font-weight:700;text-decoration:none;font-size:.9rem;background:rgba(74,222,128,.1);border:1px solid rgba(74,222,128,.25);padding:.5rem 1.2rem;border-radius:10px;}}
</style></head><body>
<div class="box">
  <div class="store-icon">🔒</div>
  <div class="badge-closed"><i class="fas fa-lock"></i> {label}</div>
  <h2>{escape(store.display_name)}</h2>
  {next_open_html}
  {wa_html}
</div></body></html>"""
    return HttpResponse(html, status=200)


def _price_list_disabled_response(store):
    from django.http import HttpResponse
    html = f"""<!DOCTYPE html><html lang="ar" dir="rtl">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(store.display_name)}</title>
<link href="{static("vendor/fonts/cairo.css")}" rel="stylesheet">
<link rel="stylesheet" href="{static("vendor/fontawesome-6.4.0/css/all.min.css")}">
<style>
:root{{--brand:{safe_accent_color(store.accent_color)};}}
*{{box-sizing:border-box;margin:0;padding:0;}}
body{{font-family:'Cairo','Segoe UI',sans-serif;background:#0f172a;color:#fff;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:2rem;}}
.box{{text-align:center;max-width:400px;}}
.store-icon{{font-size:3.5rem;margin-bottom:1.5rem;line-height:1;}}
h2{{font-size:1.55rem;font-weight:900;margin-bottom:.6rem;letter-spacing:-.01em;}}
.sub{{color:#94a3b8;font-size:.9rem;line-height:1.75;}}
</style></head><body>
<div class="box">
  <div class="store-icon">🏷️</div>
  <h2>{escape(store.display_name)}</h2>
  <p class="sub">قائمة الأسعار غير متاحة حالياً.</p>
</div></body></html>"""
    return HttpResponse(html, status=404)


def _store_disabled_response(store):
    from django.shortcuts import render as _render
    from django.http import HttpResponse
    html = f"""<!DOCTYPE html><html lang="ar" dir="rtl">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(store.display_name)}</title>
<link href="{static("vendor/fonts/cairo.css")}" rel="stylesheet">
<link rel="stylesheet" href="{static("vendor/fontawesome-6.4.0/css/all.min.css")}">
<style>
:root{{--brand:{safe_accent_color(store.accent_color)};}}
*{{box-sizing:border-box;margin:0;padding:0;}}
body{{font-family:'Cairo','Segoe UI',sans-serif;background:#0f172a;color:#fff;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:2rem;}}
.box{{text-align:center;max-width:400px;}}
.store-icon{{font-size:3.5rem;margin-bottom:1.5rem;line-height:1;}}
h2{{font-size:1.55rem;font-weight:900;margin-bottom:.6rem;letter-spacing:-.01em;}}
.sub{{color:#94a3b8;font-size:.9rem;line-height:1.75;margin-bottom:1.75rem;}}
.badge-closed{{display:inline-flex;align-items:center;gap:.5rem;background:rgba(248,113,113,.12);border:1px solid rgba(248,113,113,.28);color:#fca5a5;border-radius:30px;padding:.42rem 1.1rem;font-size:.8rem;font-weight:700;margin-bottom:1.5rem;}}
.wa-link{{display:inline-flex;align-items:center;gap:.45rem;color:#4ade80;font-weight:700;text-decoration:none;font-size:.9rem;background:rgba(74,222,128,.1);border:1px solid rgba(74,222,128,.25);padding:.5rem 1.2rem;border-radius:10px;transition:background .15s;}}
.wa-link:hover{{background:rgba(74,222,128,.18);}}
</style></head><body>
<div class="box">
  <div class="store-icon">🏪</div>
  <div class="badge-closed"><i class="fas fa-lock"></i> المتجر غير متاح حالياً</div>
  <h2>{escape(store.display_name)}</h2>
  <p class="sub">هذا المتجر غير متاح للعرض في الوقت الحالي.<br>يرجى المحاولة لاحقاً.</p>
  {'<a href="https://wa.me/'+whatsapp_digits(store.whatsapp)+'" class="wa-link"><i class="fab fa-whatsapp"></i> تواصل معنا</a>' if store.whatsapp else ''}
</div></body></html>"""
    return HttpResponse(html, status=503)


def _store_branches(store):
    """
    فروع المتجر التي يختار منها الزائر (نسخة المؤسسات فقط): الفروع النشطة التي
    متجرها متاح. الفرع بلا تخصيص محفوظ يتبع تفعيل النشاط.
    """
    from apps.core.models import Branch
    if not _is_multi_branch(store):
        return []
    own = {o.branch_id: o for o in BranchStoreSettings.objects.filter(tenant=store.tenant)}

    def enabled(branch):
        o = own.get(branch.id)
        return store.is_enabled if o is None or o.is_enabled is None else o.is_enabled

    return [b for b in Branch.objects.filter(tenant=store.tenant, is_active=True).order_by('name')
            if enabled(b)]


def _resolve_store_branch(request, store, from_session=False):
    """
    يحسم فرع الزائر. يُرجع (الفرع, قائمة الفروع)؛ الفرع None حتى يختاره الزائر صراحةً
    (لا فرع افتراضي — الطلب يذهب للفرع الذي اختاره).
    (None, []) خارج نسخة المؤسسات فلا يتغير سلوك المتجر هناك.
    """
    branches = _store_branches(store)
    if not branches:
        return None, []
    key = f'store_branch_{store.slug}'
    # الواجهة (المتجر/قائمة الأسعار): الفرع من ?branch= فقط ولا يُحفظ اختياره — الرابط العام يعرض الفروع
    # دائماً. السلة والدفع: من الجلسة (يُسجَّل عند فتح فرع من الواجهة) ولا يُغيَّر من هناك.
    chosen = request.session.get(key) if from_session else request.GET.get('branch')
    branch = next((b for b in branches if str(b.id) == str(chosen)), None)
    if branch is not None:
        request.session[key] = branch.id
    return branch, branches


def _branch_cards(store, store_branches):
    """فروع المتجر بحالتها الآن (مفتوح/مغلق وموعد الفتح) لعرضها في صفحة الاختيار."""
    cards = []
    for b in store_branches:
        st = store.for_branch(b).get_status()
        cards.append({'branch': b, 'is_open': st['is_open'], 'next_open': st.get('next_open') or ''})
    return cards


def _other_branch_cards(store, branch, store_branches):
    """بقية الفروع (لتحويل زائر وصل لفرع مغلق)."""
    if branch is None:
        return []
    return [c for c in _branch_cards(store, store_branches) if c['branch'].id != branch.id]


def _branch_required(request, store, branch, store_branches, redirect_slug=None):
    """
    نسخة المؤسسات بلا أي فرع متاح: المتجر غير متاح. وإلا صفحة اختيار الفرع لو لم يختر
    الزائر بعد؛ وإلا None.
    """
    if _is_multi_branch(store) and not store_branches:
        return _store_disabled_response(store)
    if store_branches and branch is None:
        if redirect_slug:      # السلة/الدفع: الاختيار من واجهة المتجر فقط
            return redirect('store:storefront', slug=redirect_slug)
        return render(request, 'store/choose_branch.html', {
            'store': store, 'store_branches': store_branches,
            'branch_cards': _branch_cards(store, store_branches)})
    return None


def _rx_item_names(store, cart_items):
    """أسماء منتجات السلة التي تُصرف بوصفة طبية (متاجر الصيدليات فقط)."""
    if not store.is_pharmacy:
        return []
    return [r['item'].name for r in cart_items if r['item'].requires_prescription]


def _get_products(store: StoreSettings, branch=None):
    from apps.stocks.models import StockQuantity
    from apps.items.models import Item

    qs = Item.objects.filter(
        tenant=store.tenant,
        is_active=True,
        is_sellable=True,
        item_type__in=['product', 'semi_finished'],
    ).select_related('category', 'unit')

    if not store.show_out_of_stock:
        # المتوفر فعلاً في مخزن المتجر للفرع المختار (نفس المخزن الذي تُصدر منه الفاتورة)
        stock = store_stock(store.tenant, branch)
        in_stock_ids = StockQuantity.objects.filter(
            stock=stock, quantity__gt=F('reserved_quantity')).values_list('item_id', flat=True)
        qs = qs.filter(id__in=in_stock_ids)

    return qs


# ══════════════════════════════════════════════════════════════
# PUBLIC — Storefront
# ══════════════════════════════════════════════════════════════

@branch_scope_exempt('متجر إلكتروني عام لعملاء مجهولين (بلا تسجيل دخول) — يعرض كامل كتالوج المشترك؛ لا مفهوم مستخدم بفرع هنا (request.branch دائماً None لزائر غير مسجّل)')
def storefront(request, slug):
    store = _get_store(slug)
    if getattr(store, '_disabled', False):
        return _store_disabled_response(store)
    branch, store_branches = _resolve_store_branch(request, store)
    choose = _branch_required(request, store, branch, store_branches)
    if choose:
        return choose
    store = store.for_branch(branch)
    status = store.get_status()
    if not status['is_open']:
        return _store_closed_response(store, status, _other_branch_cards(store, branch, store_branches), branch)
    products = _get_products(store, branch)

    search = request.GET.get('q', '').strip()
    if search:
        products = products.filter(
            Q(name__icontains=search) | Q(barcode__icontains=search)
        )

    category_id = request.GET.get('cat')
    if category_id:
        products = products.filter(category_id=category_id)

    from apps.items.models import Category
    categories = Category.objects.filter(
        tenant=store.tenant, is_active=True
    ).order_by('display_order', 'name')

    cart      = get_cart(request, slug)
    cart_count = sum(cart.values()) if cart else 0

    # Build stock-quantity map if the store shows quantities
    stock_qty_map = {}
    if store.show_stock_quantity:
        stock_qty_map = {k: max(v, 0) for k, v in available_quantities(
            store_stock(store.tenant, branch), products.values_list('id', flat=True)).items()}

    return render(request, 'store/storefront.html', {
        'store':         store,
        'products':      products,
        'categories':    categories,
        'cart_count':    int(cart_count),
        'search':        search,
        'category_id':   category_id,
        'status':        store.get_status(),
        'stock_qty_map': stock_qty_map,
        'branch':        branch,
        'store_branches': store_branches,
        'branch_cards':  _branch_cards(store, store_branches),
    })


# ══════════════════════════════════════════════════════════════
# PUBLIC — Price List
# ══════════════════════════════════════════════════════════════

def price_list(request, slug):
    store = get_object_or_404(StoreSettings, slug=slug)
    branch, store_branches = _resolve_store_branch(request, store)
    choose = _branch_required(request, store, branch, store_branches)
    if choose:
        return choose
    store = store.for_branch(branch)
    if not store.show_price_list:
        return _price_list_disabled_response(store)
    products = list(
        _get_products(store, branch)
        .select_related('purchase_unit')
        .prefetch_related('item_units')
        .order_by('sudan_agent', 'name')
    )
    # حفظ PDF بعد البحث: نفس مطابقة البحث في الصفحة (الاسم أو الشركة المصنعة)
    search = request.GET.get('q', '').strip().lower()
    if search:
        products = [p for p in products
                    if search in p.name.lower() or search in ((p.manufacturer or '').strip() or 'أخرى').lower()]

    from apps.items.models import Category, ItemBatch
    from django.db.models import Count
    from django.utils import timezone

    categories = Category.objects.filter(
        tenant=store.tenant, is_active=True
    ).order_by('display_order', 'name')

    cat_counts = dict(
        _get_products(store, branch).values_list('category_id').annotate(c=Count('id')).order_by()
    )
    categories = [
        {'id': cat.id, 'name': cat.name, 'count': cat_counts.get(cat.id, 0)}
        for cat in categories
    ]

    # Soonest-expiring open batch per item (for the "تاريخ الانتهاء" column)
    batch_rows = (
        ItemBatch.objects
        .filter(tenant=store.tenant, item__in=products, quantity_remaining__gt=0,
                expiry_date__isnull=False)
        .order_by('item_id', 'expiry_date')
        .values('item_id', 'expiry_date')
    )
    earliest_expiry = {}
    for row in batch_rows:
        earliest_expiry.setdefault(row['item_id'], row['expiry_date'])

    for item in products:
        item.expiry_date = earliest_expiry.get(item.id)
        # القيمة من حقل «حجم العبوة» في شاشة المنتج (كان يُقرأ من معامل وحدة الشراء فيظهر فارغاً)
        item.pack_qty = (item.pack_size or '').strip() or None
        # وحدة السعر المعروض: أصغر وحدة من وحدات الصنف (حيث تُحفظ وحدات الأصناف الحالية)،
        # وإلا حقل «وحدة البيع» القديم. قراءة item.unit وحده كانت تترك العمود فارغاً.
        units = sorted(item.item_units.all(), key=lambda u: u.factor)
        item.unit_label = units[0].name if units else (item.unit.name if item.unit_id else '')

    # Group by agent/distributor (المورد/الوكيل بحسب الكتالوج) — items with no
    # agent set fall into a single "أخرى" group at the end.
    groups = {}
    order = []
    for item in products:
        key = (item.sudan_agent or '').strip() or 'أخرى'
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(item)
    if 'أخرى' in groups:
        order.remove('أخرى')
        order.append('أخرى')
    agent_groups = [{'name': name, 'items': groups[name]} for name in order]

    return render(request, 'store/price_list.html', {
        'store':         store,
        'products':      products,
        'agent_groups':  agent_groups,
        'total_count':   len(products),
        'categories':    categories,
        'print_date':    timezone.localdate(),
        'cols':          {k: True for k in store.price_list_visible_columns()},
        'branch':        branch,
        'store_branches': store_branches,
        'branch_cards':  _branch_cards(store, store_branches),
    })


# ══════════════════════════════════════════════════════════════
# PUBLIC — Cart (AJAX + page)
# ══════════════════════════════════════════════════════════════

def _parse_qty(raw, default):
    """يحوّل الكمية المُدخلة يدوياً إلى رقم؛ القيمة غير الصالحة ترجع default."""
    try:
        qty = float(str(raw).strip())
    except (TypeError, ValueError):
        return default
    if qty != qty or qty in (float('inf'), float('-inf')):
        return default
    return qty


@require_POST
def cart_add_view(request, slug):
    store = _get_store(slug)
    if getattr(store, '_disabled', False):
        return _store_disabled_response(store)
    branch, store_branches = _resolve_store_branch(request, store, from_session=True)
    if _is_multi_branch(store) and not store_branches:
        return _store_disabled_response(store)
    store = store.for_branch(branch)
    status = store.get_status()
    if not status['is_open']:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'error': 'المتجر مغلق حالياً'}, status=403)
        return _store_closed_response(store, status, _other_branch_cards(store, branch, store_branches), branch)
    item_id = request.POST.get('item_id')
    qty     = _parse_qty(request.POST.get('qty'), default=1)
    if qty <= 0:
        qty = 1
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    if store_branches and branch is None:
        if is_ajax:
            return JsonResponse({'error': 'اختر الفرع أولاً'}, status=400)
        return redirect('store:storefront', slug=slug)
    # لا نضيف للسلة أكثر من المتاح في مخزن الفرع (بلا حجز: يُعاد التحقق عند الطلب والقبول)
    from decimal import Decimal
    in_cart = Decimal(str(get_cart(request, slug).get(str(item_id), 0)))
    have = max(available_quantities(store_stock(store.tenant, branch), [int(item_id)]).get(int(item_id), 0), 0)
    if in_cart + Decimal(str(qty)) > have:
        from apps.core.templatetags.number_format import qty as fmt_qty
        msg = f'المتاح من هذا الصنف {fmt_qty(have)} فقط' + (f' (في سلتك {fmt_qty(in_cart)})' if in_cart else '')
        if is_ajax:
            return JsonResponse({'error': msg}, status=400)
        messages.error(request, msg)
        return redirect('store:cart', slug=slug)
    cart_add(request, slug, int(item_id), qty)
    cart        = get_cart(request, slug)
    cart_count  = int(sum(cart.values()))
    if is_ajax:
        return JsonResponse({'cart_count': cart_count})
    return redirect('store:cart', slug=slug)


def _parse_item_id(value):
    """معرّف صنف من طلب الزائر: عدد صحيح موجب، وإلا None."""
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


@require_POST
def cart_remove_view(request, slug):
    item_id = _parse_item_id(request.POST.get('item_id'))
    if item_id is None:   # KT-19: طلب بلا معرّف صنف صالح كان يعطي 500
        return HttpResponseBadRequest('معرّف الصنف غير صالح.')
    cart_remove(request, slug, item_id)
    return redirect('store:cart', slug=slug)


@require_POST
def cart_update_view(request, slug):
    item_id = _parse_item_id(request.POST.get('item_id'))
    if item_id is None:   # KT-19: طلب بلا معرّف صنف صالح كان يعطي 500
        return HttpResponseBadRequest('معرّف الصنف غير صالح.')
    qty     = _parse_qty(request.POST.get('qty'), default=None)
    if qty is not None:
        cart_update(request, slug, item_id, qty)
    return redirect('store:cart', slug=slug)


def cart_view(request, slug):
    store = _get_store(slug)
    if getattr(store, '_disabled', False):
        return _store_disabled_response(store)
    cart       = get_cart(request, slug)
    cart_items = get_cart_items(slug, cart)
    subtotal   = sum(r['line_total'] for r in cart_items)
    branch, store_branches = _resolve_store_branch(request, store, from_session=True)
    choose = _branch_required(request, store, branch, store_branches, redirect_slug=slug)
    if choose:
        return choose
    store = store.for_branch(branch)
    status = store.get_status()
    if not status['is_open']:
        return _store_closed_response(store, status, _other_branch_cards(store, branch, store_branches), branch)
    shortages = cart_shortages(store_stock(store.tenant, branch), cart_items)
    return render(request, 'store/cart.html', {
        'shortages':  shortages,
        'shortage_ids': [s['item'].id for s in shortages],
        'branch':     branch,
        'store_branches': store_branches,
        'store':      store,
        'cart_items': cart_items,
        'subtotal':   subtotal,
        'rx_items':   _rx_item_names(store, cart_items),
    })


# ══════════════════════════════════════════════════════════════
# PUBLIC — Checkout
# ══════════════════════════════════════════════════════════════

def checkout_view(request, slug):
    store = _get_store(slug)
    if getattr(store, '_disabled', False):
        return _store_disabled_response(store)
    cart       = get_cart(request, slug)
    cart_items = get_cart_items(slug, cart)

    if not cart_items:
        return redirect('store:storefront', slug=slug)

    subtotal = sum(r['line_total'] for r in cart_items)
    branch, store_branches = _resolve_store_branch(request, store, from_session=True)
    choose = _branch_required(request, store, branch, store_branches, redirect_slug=slug)
    if choose:
        return choose
    store = store.for_branch(branch)
    status = store.get_status()
    if not status['is_open']:
        return _store_closed_response(store, status, _other_branch_cards(store, branch, store_branches), branch)
    # كميات السلة يجب أن تتوفر في مخزن الفرع قبل إتمام الطلب
    shortages = cart_shortages(store_stock(store.tenant, branch), cart_items)
    if shortages:
        messages.error(request, shortage_message(shortages))
        return redirect('store:cart', slug=slug)
    branch_ctx = {'branch': branch, 'store_branches': store_branches,
                  'rx_items': _rx_item_names(store, cart_items)}

    if request.method == 'POST':
        name   = request.POST.get('name', '').strip()
        phone  = request.POST.get('phone', '').strip()
        pm     = request.POST.get('payment_method', 'bank')
        addr   = request.POST.get('address', '').strip()
        notes  = request.POST.get('notes', '').strip()

        errors = {}
        if not name:
            errors['name'] = 'الاسم مطلوب'
        if not phone:
            errors['phone'] = 'رقم الهاتف مطلوب'
        if pm not in ('bank', 'credit'):
            errors['payment_method'] = 'طريقة دفع غير صالحة'
        # الوصفة الطبية اختيارية دائماً؛ إن أُرفقت يجب أن تكون ملفاً صالحاً (متاجر الصيدليات فقط)
        prescription = request.FILES.get('prescription') if store.is_pharmacy else None
        if prescription:
            rx_error = validate_prescription_file(prescription)
            if rx_error:
                errors['prescription'] = rx_error
        if store.min_order_amount > 0 and subtotal < store.min_order_amount:
            errors['min_order'] = f'الحد الأدنى للطلب {store.min_order_amount:,.0f}'

        if not errors:
            try:
                order = place_order(
                store=store,
                cart_items=cart_items,
                customer_data={
                    'name':           name,
                    'phone':          phone,
                    'address':        addr,
                    'notes':          notes,
                    'payment_method': pm,
                    'prescription':   prescription,
                },
                branch=branch,
                )
            except ValueError as exc:   # الكمية نفدت بين عرض الصفحة والإرسال
                messages.error(request, str(exc))
                return redirect('store:cart', slug=slug)
            cart_clear(request, slug)
            return redirect('store:order_confirm', slug=slug, token=order.token)

        return render(request, 'store/checkout.html', {
            'store':      store,
            'cart_items': cart_items,
            'subtotal':   subtotal,
            'errors':     errors,
            'post':       request.POST,
            **branch_ctx,
        })

    return render(request, 'store/checkout.html', {
        'store':      store,
        'cart_items': cart_items,
        'subtotal':   subtotal,
        **branch_ctx,
    })


# ══════════════════════════════════════════════════════════════
# PUBLIC — Order Confirmation
# ══════════════════════════════════════════════════════════════

def order_confirm_view(request, slug, token):
    store = _get_store(slug, require_enabled=False)  # allow even if disabled after order placed
    order = get_object_or_404(OnlineOrder, token=token, store=store)
    return render(request, 'store/order_confirm.html', {
        'store': store.for_branch(order.branch),
        'order': order,
        'rx_items': list(order.lines.filter(requires_prescription=True).values_list('item_name', flat=True)),
    })


# ══════════════════════════════════════════════════════════════
# MANAGE — Store Settings
# ══════════════════════════════════════════════════════════════

@login_required
@require_permission('view_store_settings')
def manage_settings(request):
    from .models import DAYS_AR, DAYS_ORDER, DEFAULT_HOURS
    tenant = request.tenant
    if not tenant:
        return redirect('/')
    if not tenant.plan_allows('store'):
        from django.contrib import messages as _msgs
        _msgs.error(request, 'المتجر الإلكتروني متاح للباقة الاحترافية فما فوق.')
        return redirect('core:subscription')

    store, _ = StoreSettings.objects.get_or_create(
        tenant=tenant,
        defaults={'display_name': tenant.name},
    )

    multi_branch = _is_multi_branch(store)

    if request.method == 'POST' and multi_branch:
        # نسخة المؤسسات: مدير النشاط يضبط هوية المتجر الواحد فقط؛ الباقي (تفعيل، دوام، دفع،
        # عرض...) لكل فرع في صفحته — فلا نمسّ أي حقل آخر
        store.display_name = request.POST.get('display_name', '').strip() or tenant.name
        store.description  = request.POST.get('description', '').strip()
        new_slug = request.POST.get('slug', '').strip()
        if new_slug and new_slug != store.slug:
            if not StoreSettings.objects.filter(slug=new_slug).exclude(pk=store.pk).exists():
                store.slug = new_slug
        store.save()
        messages.success(request, 'تم حفظ إعدادات المتجر بنجاح.')
        return redirect('store:manage_settings')

    if request.method == 'POST':
        store.is_enabled        = request.POST.get('is_enabled') == 'on'
        store.display_name      = request.POST.get('display_name', '').strip() or tenant.name
        store.description       = request.POST.get('description', '').strip()
        store.accent_color      = safe_accent_color(request.POST.get('accent_color', DEFAULT_ACCENT))
        store.whatsapp          = whatsapp_digits(request.POST.get('whatsapp', ''))
        store.show_out_of_stock   = request.POST.get('show_out_of_stock') == 'on'
        store.show_prices         = request.POST.get('show_prices') == 'on'
        store.show_stock_quantity = request.POST.get('show_stock_quantity') == 'on'
        store.show_price_list     = request.POST.get('show_price_list') == 'on'
        valid_cols = {k for k, _ in StoreSettings.PRICE_LIST_COLUMNS}
        store.price_list_columns = [c for c in request.POST.getlist('price_list_columns') if c in valid_cols]
        store.min_order_amount    = request.POST.get('min_order_amount') or 0
        store.bank_details      = request.POST.get('bank_details', '').strip()
        store.delivery_message  = request.POST.get('delivery_message', '').strip()
        store.status_override   = request.POST.get('status_override', 'auto')
        # "always open" implies the store should be publicly accessible
        if store.status_override == 'open':
            store.is_enabled = True
        store.open_message      = request.POST.get('open_message', '').strip()
        store.closed_message    = request.POST.get('closed_message', '').strip()

        # Working hours
        wh = {}
        for day in DAYS_ORDER:
            wh[day] = {
                'enabled': request.POST.get(f'day_{day}_enabled') == 'on',
                'open':    request.POST.get(f'day_{day}_open', '08:00'),
                'close':   request.POST.get(f'day_{day}_close', '22:00'),
            }
        store.working_hours = wh

        new_slug = request.POST.get('slug', '').strip()
        if new_slug and new_slug != store.slug:
            if not StoreSettings.objects.filter(slug=new_slug).exclude(pk=store.pk).exists():
                store.slug = new_slug

        if 'cover_image' in request.FILES:
            from apps.core.uploads import clean_image_upload
            try:
                store.cover_image = clean_image_upload(request.FILES['cover_image'])
            except ValueError as exc:
                # بقية الإعدادات تُحفظ، والغلاف وحده يُرفض برسالة (المراجع الثاني B10)
                store.save()
                messages.error(request, str(exc))
                return redirect('store:manage_settings')

        store.save()
        messages.success(request, 'تم حفظ إعدادات المتجر بنجاح.')
        return redirect('store:manage_settings')

    pending_count = (OnlineOrder.objects.filter(tenant=tenant, status='pending').count()
                     if request.user.has_perm_key('view_store_orders') else 0)
    hours = store.working_hours or DEFAULT_HOURS

    return render(request, 'store/manage_settings.html', {
        'multi_branch':  multi_branch,
        'store':         store,
        'pending_count': pending_count,
        'status':        store.get_status(),
        'hours':         hours,
        'days':          [(d, DAYS_AR[d]) for d in DAYS_ORDER],
        'price_list_columns': [
            (k, label, k in store.price_list_visible_columns())
            for k, label in StoreSettings.PRICE_LIST_COLUMNS
        ],
    })


# ══════════════════════════════════════════════════════════════
# MANAGE — Branch store settings (نسخة المؤسسات: الفرع يعدّل بياناته بنفسه)
# ══════════════════════════════════════════════════════════════

@login_required
@require_permission('manage_branch_store_settings')
def manage_branch_settings(request):
    from .models import DAYS_AR, DAYS_ORDER, DEFAULT_HOURS
    tenant = request.tenant
    branch = getattr(request, 'branch', None)
    if not tenant or branch is None:
        return redirect('/')
    if not tenant.plan_allows('store'):
        messages.error(request, 'المتجر الإلكتروني متاح للباقة الاحترافية فما فوق.')
        return redirect('core:subscription')
    store = StoreSettings.objects.filter(tenant=tenant).first()
    if store is None:
        messages.error(request, 'لم يُنشئ مدير النشاط المتجر الإلكتروني بعد.')
        return redirect('core:dashboard')

    own, _ = BranchStoreSettings.objects.get_or_create(tenant=tenant, branch=branch)

    if request.method == 'POST':
        post = request.POST
        own.is_enabled        = post.get('is_enabled') == 'on'
        own.whatsapp          = whatsapp_digits(post.get('whatsapp', ''))
        own.bank_details      = post.get('bank_details', '').strip()
        own.delivery_message  = post.get('delivery_message', '').strip()
        for f in BranchStoreSettings.TRISTATE_FIELDS:
            setattr(own, f, post.get(f) == 'on')
        valid_cols = {k for k, _ in StoreSettings.PRICE_LIST_COLUMNS}
        own.price_list_columns = [c for c in post.getlist('price_list_columns') if c in valid_cols]
        try:
            own.min_order_amount = max(Decimal(post.get('min_order_amount') or 0), Decimal(0))
        except InvalidOperation:
            own.min_order_amount = Decimal(0)
        status = post.get('status_override', 'auto')
        own.status_override = status if status in dict(StoreSettings.OVERRIDE_CHOICES) else 'auto'
        own.open_message    = post.get('open_message', '').strip()
        own.closed_message  = post.get('closed_message', '').strip()
        own.working_hours = {
            day: {
                'enabled': post.get(f'day_{day}_enabled') == 'on',
                'open':    post.get(f'day_{day}_open', '08:00'),
                'close':   post.get(f'day_{day}_close', '22:00'),
            } for day in DAYS_ORDER
        }
        own.save()
        messages.success(request, 'تم حفظ إعدادات متجر الفرع.')
        return redirect('store:manage_branch_settings')

    effective = store.for_branch(branch)
    all_cols = [k for k, _ in StoreSettings.PRICE_LIST_COLUMNS]
    chosen_cols = set(effective.price_list_columns or all_cols)
    pending_count = OnlineOrder.objects.filter(tenant=tenant, branch=branch, status='pending').count()
    return render(request, 'store/manage_branch_settings.html', {
        'store':         effective,
        'branch':        branch,
        'status':        effective.get_status(),
        'pending_count': pending_count,
        'hours':         effective.working_hours or DEFAULT_HOURS,
        'days':          [(d, DAYS_AR[d]) for d in DAYS_ORDER],
        'price_list_columns': [
            (k, label, k in chosen_cols) for k, label in StoreSettings.PRICE_LIST_COLUMNS
        ],
    })


# ══════════════════════════════════════════════════════════════
# MANAGE — Orders List
# ══════════════════════════════════════════════════════════════

def _scoped_orders(request, tenant):
    """
    طلبات نطاق الطلب: الفرع يرى طلباته فقط (هو من يقبلها ويُصدر فاتورتها)؛
    بلا فرع (النسخ بلا فروع): كل طلبات المشترك.
    """
    orders = OnlineOrder.objects.filter(tenant=tenant)
    branch = getattr(request, 'branch', None)
    if branch is not None:
        orders = orders.filter(branch=branch)
    return orders


@login_required
def qr_poster(request):
    """ملصق رمز QR للمتجر (A4): يُطبع أو يُحفظ PDF. ?branch= لملصق متجر فرع بعينه."""
    import segno
    from apps.core.models import Branch
    store = get_object_or_404(StoreSettings, tenant=request.tenant)
    branch = getattr(request, 'branch', None)
    if branch is None and request.GET.get('branch', '').isdigit():
        branch = get_object_or_404(Branch, pk=request.GET['branch'], tenant=request.tenant)
    url = request.build_absolute_uri(reverse('store:storefront', args=[store.slug]))
    name = store.display_name or request.tenant.name
    if branch:
        url, name = f'{url}?branch={branch.pk}', f'{name} — {branch.name}'
    qr = segno.make(url, error='m').svg_data_uri(scale=10, border=1)
    return render(request, 'store/qr_poster.html', {'store_url': url, 'store_name': name, 'qr': qr})


@login_required
@require_permission('view_store_orders')
def manage_orders(request):
    tenant = request.tenant
    if not tenant:
        return redirect('/')
    if not tenant.plan_allows('store'):
        from django.contrib import messages as _msgs
        _msgs.error(request, 'المتجر الإلكتروني متاح للباقة الاحترافية فما فوق.')
        return redirect('core:subscription')

    status_filter = request.GET.get('status', 'pending')
    scoped = _scoped_orders(request, tenant)
    orders = scoped.select_related('store', 'sale_invoice', 'branch')

    if status_filter in ('pending', 'approved', 'rejected'):
        orders = orders.filter(status=status_filter)

    counts = {key: scoped.filter(status=key).count() for key in ('pending', 'approved', 'rejected')}

    return render(request, 'store/manage_orders.html', {
        'orders':        orders,
        'status_filter': status_filter,
        'counts':        counts,
        'can_manage':    request.user.has_perm_key('manage_store_orders'),
        # رابط المتجر ورمز QR الخاص بفرع المستخدم (يفتح المتجر على فرعه مباشرة)
        'store':         StoreSettings.objects.filter(tenant=tenant).first(),
        'show_branch':   tenant.is_enterprise() and getattr(request, 'branch', None) is None,
    })


# ══════════════════════════════════════════════════════════════
# MANAGE — Order Detail
# ══════════════════════════════════════════════════════════════

@login_required
@require_permission('view_store_orders')
def manage_order_detail(request, pk):
    tenant = request.tenant
    order  = get_object_or_404(_scoped_orders(request, tenant), pk=pk)
    enforce_branch_ownership(request, order)
    lines  = list(order.lines.select_related('item'))
    can_manage = request.user.has_perm_key('manage_store_orders')
    # بلا حجز: نُظهر للفرع قبل القبول ما لم يعد متوفراً في مخزنه
    shortages = []
    if can_manage and order.status == 'pending':
        shortages = cart_shortages(store_stock(tenant, order.branch),
                                   [{'item': ln.item, 'qty': ln.quantity} for ln in lines])
    return render(request, 'store/manage_order_detail.html', {
        'order': order,
        'lines': lines,
        'can_manage': can_manage,
        'shortages': shortages,
    })


@login_required
@require_permission('view_store_orders')
def manage_order_prescription(request, pk):
    """تنزيل/عرض الوصفة الطبية المرفقة — للمصرَّح لهم بطلبات المتجر وضمن فرع الطلب فقط."""
    import mimetypes
    from django.http import FileResponse, Http404
    order = get_object_or_404(_scoped_orders(request, request.tenant), pk=pk)
    enforce_branch_ownership(request, order)
    if not order.prescription:
        raise Http404
    try:
        handle = order.prescription.open('rb')
    except (FileNotFoundError, OSError):
        raise Http404
    ctype = mimetypes.guess_type(order.prescription.name)[0] or 'application/octet-stream'
    response = FileResponse(handle, content_type=ctype)
    response['Content-Disposition'] = 'inline'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, no-store'
    return response


# ══════════════════════════════════════════════════════════════
# MANAGE — Approve / Reject (AJAX POST)
# ══════════════════════════════════════════════════════════════

@login_required
@require_permission('manage_store_orders')
@require_POST
def manage_order_approve(request, pk):
    tenant = request.tenant
    order  = get_object_or_404(_scoped_orders(request, tenant), pk=pk, status='pending')
    enforce_branch_ownership(request, order)
    try:
        invoice = approve_order(order, request.user)
        return JsonResponse({
            'success':    True,
            'invoice_id': invoice.pk,
            'invoice_url': f'/sales/{invoice.pk}/',
            'message':   f'تم إنشاء الفاتورة {invoice.invoice_number} بنجاح.',
        })
    except Exception as exc:
        return JsonResponse({'success': False, 'error': public_error(exc)}, status=400)


@login_required
@require_permission('manage_store_orders')
@require_POST
def manage_order_reject(request, pk):
    tenant = request.tenant
    order  = get_object_or_404(_scoped_orders(request, tenant), pk=pk, status='pending')
    enforce_branch_ownership(request, order)
    reject_order(order)
    return JsonResponse({'success': True})
