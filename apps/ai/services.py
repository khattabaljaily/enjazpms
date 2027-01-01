"""
AI Services — DeepSeek integration for ENJAZ
================================================
Collects real business data per tenant, then queries DeepSeek to generate
Arabic business insights, chat responses, and smart notification analysis.
"""

import json
import time
import logging
import requests
from decimal import Decimal
from django.conf import settings
from django.utils import timezone
from datetime import timedelta
from django.db.models import Sum, Count, Q, F

from apps.core.constants import CURRENCY_AR
from apps.core.models import AI_PAUSED_MESSAGE, current_ai_paused

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────
# DeepSeek API call
# ──────────────────────────────────────────────────────────────

def _post_deepseek(payload: dict, timeout: float = 60, attempts: int = 2):
    """
    يرسل payload إلى DeepSeek مع محاولة ثانية عند التعثر المؤقت.
    يرجع (message_dict, None) عند النجاح أو (None, رسالة_خطأ_للمستخدم).
    attempts=1 لاستدعاءات داخل طلب مستخدم لها ميزانية وقت محدودة (مثل معاينة الاستيراد).
    """
    if current_ai_paused.get():
        return None, AI_PAUSED_MESSAGE
    api_key = settings.DEEPSEEK_API_KEY
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    # محاولة ثانية واحدة عند تعثر مؤقت (مهلة/انقطاع/خطأ 5xx من المزوّد) بدل
    # إظهار فشل للمستخدم من أول محاولة.
    last_error = None
    for attempt in range(attempts):
        try:
            response = requests.post(settings.DEEPSEEK_API_URL, headers=headers, json=payload,
                                     timeout=timeout)
            if response.status_code >= 500 and attempt < attempts - 1:
                logger.warning("DeepSeek API %s — retrying", response.status_code)
                continue
            response.raise_for_status()
            message = response.json()["choices"][0]["message"]
            if (message.get("content") or "").strip() or message.get("tool_calls"):
                return message, None
            logger.warning("DeepSeek returned an empty reply")
            last_error = 'empty'
        except (requests.Timeout, requests.ConnectionError) as exc:
            logger.warning("DeepSeek API transient error: %s", exc)
            last_error = exc
            continue
        except requests.RequestException as exc:
            logger.error("DeepSeek API error: %s", exc)
            return None, "تعذّر الاتصال بالمساعد الذكي في الوقت الحالي."
        except (KeyError, IndexError, ValueError) as exc:
            logger.error("DeepSeek response parse error: %s", exc)
            return None, "حدث خطأ أثناء معالجة رد المساعد الذكي."

    if isinstance(last_error, requests.Timeout):
        return None, "انتهت مهلة الاتصال بالمساعد الذكي. يرجى المحاولة مرة أخرى."
    if last_error == 'empty':
        return None, "لم يصل رد من المساعد الذكي. أعد صياغة سؤالك أو حاول مرة أخرى."
    return None, "تعذّر الاتصال بالمساعد الذكي في الوقت الحالي."


MAX_TOOL_ROUNDS = 8
# Gunicorn يقتل العامل بعد 30 ثانية افتراضياً: لا نبدأ جولة أدوات جديدة بعد هذه المدة.
TOOL_TIME_BUDGET = 16


def _call_deepseek(messages: list, max_tokens: int = 600, tools: list | None = None,
                   tool_runner=None) -> str:
    """
    Send messages to DeepSeek and return the assistant reply.

    مع tools/tool_runner: حلقة function calling — ينفّذ المساعد استعلامات على
    بيانات النشاط (tool_runner(name, arguments_json) -> نص) ثم يكتب الجواب.
    """
    if current_ai_paused.get():
        return AI_PAUSED_MESSAGE
    api_key = settings.DEEPSEEK_API_KEY
    if not api_key:
        return "مفتاح API غير مُعيَّن. يرجى إضافة DEEPSEEK_API_KEY في secrets.json."

    payload = {
        "model": settings.DEEPSEEK_MODEL,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.3 if tools else 0.7,
    }
    if not tools:
        message, error = _post_deepseek(payload)
        return error if error else message["content"].strip()

    payload["tools"] = tools
    convo = list(messages)
    started = time.monotonic()
    for round_no in range(MAX_TOOL_ROUNDS + 1):
        elapsed = time.monotonic() - started
        if round_no == MAX_TOOL_ROUNDS or elapsed > TOOL_TIME_BUDGET:
            # آخر جولة (عدد الجولات أو الوقت): اطلب الجواب النهائي بما جُمع دون مزيد من الأدوات.
            payload.pop("tools", None)
            convo.append({"role": "user", "content":
                          "اكتب الآن الجواب النهائي بالاعتماد على النتائج التي حصلت عليها."})
            final = True
        else:
            final = False
        payload["messages"] = convo
        message, error = _post_deepseek(payload, timeout=40 if final else 25)
        if error:
            return error
        calls = message.get("tool_calls")
        if not calls or final:
            return (message.get("content") or "").strip() or "تعذّر إكمال الجواب. أعد صياغة سؤالك."
        convo.append({"role": "assistant", "content": message.get("content") or "", "tool_calls": calls})
        for call in calls:
            fn = call.get("function") or {}
            result = tool_runner(fn.get("name", ""), fn.get("arguments", "")) if tool_runner else \
                json.dumps({"error": "الأدوات غير متاحة"}, ensure_ascii=False)
            convo.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": result})
    return "تعذّر إكمال الجواب. أعد صياغة سؤالك."


# ──────────────────────────────────────────────────────────────
# Business context builder
# ──────────────────────────────────────────────────────────────

def _decimal_to_float(value):
    """Convert Decimal to float for JSON serialization."""
    return float(value) if isinstance(value, Decimal) else value


def _can_see_cost(user) -> bool:
    """بدون مستخدم (مهام مجدولة لمدير النشاط) = السلوك السابق."""
    if user is None:
        return True
    from apps.accounts.cost_visibility import can_view_cost
    return can_view_cost(user)


def _is_enterprise_owner(tenant, user) -> bool:
    """
    مدير النشاط (is_tenant_admin) في نسخة المؤسسات مقيّد الآن بصلاحيات إدارية
    فقط — لا وصول مباشر للمبيعات/المشتريات/العملاء/الموردين/المصروفات/
    الخزائن/رواتب الموظفين (راجع ENTERPRISE_OWNER_EXCLUDED_CATEGORIES في
    apps/accounts/permissions.py). محتوى الذكاء الاصطناعي يجب أن يعكس هذا:
    راجع _ENTERPRISE_OWNER_PERSONA أدناه.
    """
    return bool(
        tenant and tenant.is_enterprise()
        and user is not None and getattr(user, 'is_tenant_admin', False)
    )


def _user_branch(user):
    """فرع المستخدم (مدير فرع/موظف فرع) أو None للمستخدم المركزي/نسخ بلا فروع."""
    return getattr(user, 'branch', None) if user is not None else None


def _collect_owner_overview(tenant) -> dict:
    """
    صورة شاملة لكل فرع لمدير النشاط في نسخة المؤسسات: بيانات الفرع، إدارته،
    مبيعاته ومشترياته ومصروفاته، المخزون، الخزائن، وأسماء/أرصدة العملاء والموردين
    والمناديب والموظفين. كل فرع يُجمَّع بمعزل عن غيره (فلترة صارمة بالفرع).
    """
    from apps.core.models import Branch
    from apps.accounts.models import User
    from apps.core.utils import filter_by_branch_strict
    from apps.sales.models import SaleInvoice, SaleInvoiceLine, SaleReturn, CustomerLedger
    from apps.purchases.models import PurchaseInvoice, SupplierLedger
    from apps.expenses.models import Expense
    from apps.stocks.models import Stock, StockQuantity
    from apps.customers.models import Customer
    from apps.suppliers.models import Supplier
    from apps.agents.models import Agent
    from apps.employees.models import Employee
    from apps.treasury.models import Treasury

    now = timezone.localdate()
    month_ago = now - timedelta(days=30)
    prev_month_ago = now - timedelta(days=60)
    week_ago = now - timedelta(days=7)
    f = _decimal_to_float

    branches = []
    for b in Branch.objects.filter(tenant=tenant, is_active=True).select_related('manager').order_by('name'):
        sales = filter_by_branch_strict(SaleInvoice.objects.filter(
            tenant=tenant, status__in=SaleInvoice.REVENUE_STATUSES, invoice_date__gte=month_ago), b)
        prev_sales = filter_by_branch_strict(SaleInvoice.objects.filter(
            tenant=tenant, status__in=SaleInvoice.REVENUE_STATUSES,
            invoice_date__gte=prev_month_ago, invoice_date__lt=month_ago), b)
        week_sales = sales.filter(invoice_date__gte=week_ago)
        today_sales = sales.filter(invoice_date=now)
        purchases = filter_by_branch_strict(PurchaseInvoice.objects.filter(
            tenant=tenant, status__in=PurchaseInvoice.EFFECTIVE_STATUSES, invoice_date__gte=month_ago), b)
        expenses = Expense.unscoped.filter(tenant=tenant, branch=b, expense_date__gte=month_ago)
        returns_total = SaleReturn.objects.filter(
            tenant=tenant, branch=b, status='confirmed', return_date__gte=month_ago,
        ).aggregate(t=Sum('total_returned'))['t'] or 0

        low_qs = (filter_by_branch_strict(StockQuantity.objects.filter(
            tenant=tenant, item__is_active=True,
            quantity__lte=F('item__min_quantity')).exclude(item__item_type='service'), b, field='stock__branch')
            .select_related('item', 'stock').order_by('quantity'))
        low_stock_items = [
            {'item': sq.item.name, 'current': f(sq.quantity), 'min': f(sq.item.min_quantity), 'stock': sq.stock.name}
            for sq in low_qs[:10]
        ]
        stock_value = filter_by_branch_strict(StockQuantity.objects.filter(
            tenant=tenant, quantity__gt=0), b, field='stock__branch'
        ).aggregate(v=Sum(F('quantity') * F('item__cost_price')))['v'] or 0

        top_items = [
            {'name': r['item__name'], 'qty': f(r['q']), 'revenue': f(r['r'])}
            for r in filter_by_branch_strict(SaleInvoiceLine.objects.filter(
                invoice__tenant=tenant, invoice__status__in=SaleInvoice.REVENUE_STATUSES,
                invoice__invoice_date__gte=month_ago), b, field='invoice__stock__branch')
            .values('item__name').annotate(q=Sum('quantity'), r=Sum('line_total')).order_by('-r')[:5]
        ]

        cust_ledger = CustomerLedger.objects.filter(tenant=tenant, customer__branch=b)
        receivables = cust_ledger.aggregate(t=Sum('amount'))['t'] or 0
        top_debtors = [
            {'name': r['customer__name'], 'balance': f(r['bal'])}
            for r in cust_ledger.values('customer__name').annotate(bal=Sum('amount'))
            .filter(bal__gt=0).order_by('-bal')[:8]
        ]
        sup_ledger = SupplierLedger.objects.filter(tenant=tenant, supplier__branch=b)
        payables = sup_ledger.aggregate(t=Sum('amount'))['t'] or 0
        top_creditors = [
            {'name': r['supplier__name'], 'balance': f(r['bal'])}
            for r in sup_ledger.values('supplier__name').annotate(bal=Sum('amount'))
            .filter(bal__gt=0).order_by('-bal')[:8]
        ]
        top_customers = [
            {'name': r['customer__name'], 'revenue': f(r['r'])}
            for r in sales.filter(customer__isnull=False).values('customer__name')
            .annotate(r=Sum('grand_total')).order_by('-r')[:5]
        ]

        customers_qs = Customer.unscoped.filter(tenant=tenant, branch=b, is_active=True)
        suppliers_qs = Supplier.unscoped.filter(tenant=tenant, branch=b, is_active=True)
        agents = list(Agent.unscoped.filter(tenant=tenant, branch=b, is_active=True).values_list('name', flat=True)[:15])
        employees_qs = Employee.unscoped.filter(tenant=tenant, branch=b, is_active=True)
        employees = [
            {'name': e.name, 'position': e.position, 'salary': f(e.base_salary)}
            for e in employees_qs.order_by('name')[:20]
        ]
        users = [
            {'name': u.get_full_name() or u.username,
             'role': 'مدير الفرع' if (u.is_branch_supervisor or u.id == b.manager_id) else 'موظف'}
            for u in User.objects.filter(tenant=tenant, branch=b, is_active=True).order_by('username')[:20]
        ]
        treasuries = [
            {'name': t.name, 'balance': f(t.current_balance), 'currency': t.currency}
            for t in Treasury.objects.filter(tenant=tenant, branch=b, is_active=True)
        ]
        expense_by_cat = [
            {'category': r['category__name'], 'total': f(r['t'])}
            for r in expenses.values('category__name').annotate(t=Sum('amount')).order_by('-t')[:5]
        ]

        revenue = f(sales.aggregate(t=Sum('grand_total'))['t'] or 0)
        purchases_total = f(purchases.aggregate(t=Sum('grand_total'))['t'] or 0)
        branches.append({
            'name': b.name,
            'code': b.code,
            'address': b.address,
            'phone': b.phone,
            'is_default': b.is_default,
            'manager': (b.manager.get_full_name() or b.manager.username) if b.manager_id else '',
            'has_manager': b.manager_id is not None,
            'stocks': list(Stock.objects.filter(tenant=tenant, branch=b, is_active=True).values_list('name', flat=True)),
            'revenue': revenue,
            'prev_revenue': f(prev_sales.aggregate(t=Sum('grand_total'))['t'] or 0),
            'weekly_revenue': f(week_sales.aggregate(t=Sum('grand_total'))['t'] or 0),
            'today_revenue': f(today_sales.aggregate(t=Sum('grand_total'))['t'] or 0),
            'invoices': sales.count(),
            'returns': f(returns_total),
            'purchases': purchases_total,
            'expenses': f(expenses.aggregate(t=Sum('amount'))['t'] or 0),
            'expense_by_category': expense_by_cat,
            'receivables': f(receivables),
            'payables': f(payables),
            'stock_value': f(stock_value),
            'low_stock_items': low_stock_items,
            'low_stock_count': low_qs.values('item').distinct().count(),
            'top_items': top_items,
            'top_customers': top_customers,
            'top_debtors': top_debtors,
            'top_creditors': top_creditors,
            'customers_count': customers_qs.count(),
            'suppliers_count': suppliers_qs.count(),
            'customer_names': list(customers_qs.order_by('name').values_list('name', flat=True)[:25]),
            'supplier_names': list(suppliers_qs.order_by('name').values_list('name', flat=True)[:25]),
            'agents': agents,
            'employees': employees,
            'users': users,
            'active_users': len(users),
            'treasuries': treasuries,
        })

    top_items_qs = (
        SaleInvoiceLine.objects
        .filter(invoice__tenant=tenant, invoice__status__in=SaleInvoice.REVENUE_STATUSES,
                invoice__invoice_date__gte=month_ago)
        .values('item__name')
        .annotate(total_qty=Sum('quantity'), total_rev=Sum('line_total'))
        .order_by('-total_rev')[:5]
    )
    top_items = [
        {'name': r['item__name'], 'qty': f(r['total_qty']), 'revenue': f(r['total_rev'])}
        for r in top_items_qs
    ]

    return {
        'mode': 'owner_overview',
        'period': f"{month_ago} → {now}",
        'currency': tenant.currency or 'SDG',
        'branches': branches,
        'top_selling_items': top_items,
    }


def collect_business_context(tenant, user=None) -> dict:
    """
    Gather key business metrics for the last 30 days for the given tenant.
    Returns a serializable dict suitable for embedding in the AI prompt.

    - مدير النشاط في نسخة المؤسسات: ملخص إحصائي لكل فرع بلا تفاصيل عملاء/موردين.
    - مدير/موظف فرع: بيانات فرعه وحده فقط.
    - غير ذلك (نسخ بلا فروع): بيانات النشاط كاملة كالمعتاد.
    """
    if _is_enterprise_owner(tenant, user):
        return _collect_owner_overview(tenant)

    from apps.core.utils import filter_by_branch_strict
    from apps.sales.models import SaleInvoice, SaleInvoiceLine
    from apps.items.models import Item
    from apps.stocks.models import StockQuantity
    from apps.customers.models import Customer
    from apps.purchases.models import PurchaseInvoice
    from apps.expenses.models import Expense

    branch = _user_branch(user)
    now = timezone.localdate()
    month_ago = now - timedelta(days=30)
    week_ago = now - timedelta(days=7)

    # ── Sales ────────────────────────────────────────────────
    confirmed_sales = filter_by_branch_strict(SaleInvoice.objects.filter(
        tenant=tenant, status__in=SaleInvoice.REVENUE_STATUSES
    ), branch)
    monthly_sales = confirmed_sales.filter(invoice_date__gte=month_ago)
    weekly_sales  = confirmed_sales.filter(invoice_date__gte=week_ago)

    monthly_revenue = _decimal_to_float(
        monthly_sales.aggregate(t=Sum('grand_total'))['t'] or 0
    )
    weekly_revenue = _decimal_to_float(
        weekly_sales.aggregate(t=Sum('grand_total'))['t'] or 0
    )
    monthly_invoice_count = monthly_sales.count()

    # ── Top selling items (by revenue) ───────────────────────
    top_items_qs = (
        filter_by_branch_strict(
            SaleInvoiceLine.objects.filter(
                invoice__tenant=tenant, invoice__status__in=SaleInvoice.REVENUE_STATUSES,
                invoice__invoice_date__gte=month_ago),
            branch, field='invoice__stock__branch')
        .values('item__name')
        .annotate(total_qty=Sum('quantity'), total_rev=Sum('line_total'))
        .order_by('-total_rev')[:5]
    )
    top_items = [
        {
            'name': r['item__name'],
            'qty': _decimal_to_float(r['total_qty']),
            'revenue': _decimal_to_float(r['total_rev']),
        }
        for r in top_items_qs
    ]

    # ── Low stock items ───────────────────────────────────────
    low_stock_qs = (
        filter_by_branch_strict(
            StockQuantity.objects
            .filter(tenant=tenant, item__is_active=True)
            .exclude(item__item_type='service')
            .filter(quantity__lte=F('item__min_quantity')),
            branch, field='stock__branch')
        .select_related('item', 'stock')
        .order_by('quantity')[:10]
    )
    low_stock = [
        {
            'item': sq.item.name,
            'current': _decimal_to_float(sq.quantity),
            'min': _decimal_to_float(sq.item.min_quantity),
            'stock': sq.stock.name,
        }
        for sq in low_stock_qs
    ]

    # ── Top customer debtors ─────────────────────────────────
    from apps.sales.models import CustomerLedger
    debtor_qs = (
        filter_by_branch_strict(CustomerLedger.objects.filter(tenant=tenant), branch, field='customer__branch')
        .values('customer__name')
        .annotate(balance=Sum('amount'))
        .filter(balance__gt=0)
        .order_by('-balance')[:5]
    )
    top_debtors = [
        {'name': r['customer__name'], 'balance': _decimal_to_float(r['balance'])}
        for r in debtor_qs
    ]

    # ── Monthly expenses ─────────────────────────────────────
    monthly_expenses = _decimal_to_float(
        Expense.objects
        .filter(tenant=tenant, expense_date__gte=month_ago)
        .for_branch(branch, strict=True)
        .aggregate(t=Sum('amount'))['t'] or 0
    )

    # ── Recent purchases ─────────────────────────────────────
    recent_purchases = (
        filter_by_branch_strict(PurchaseInvoice.objects.filter(
            tenant=tenant, status__in=PurchaseInvoice.EFFECTIVE_STATUSES, invoice_date__gte=month_ago
        ), branch)
        .aggregate(t=Sum('grand_total'))['t'] or 0
    )
    monthly_purchases = _decimal_to_float(recent_purchases)

    # ── Employee payroll (last 30 days) ───────────────────────
    employee_data = {}
    try:
        from apps.employees.models import Employee, EmployeeSalaryPayment, EmployeeAdvance
        employee_count = Employee.objects.filter(tenant=tenant, is_active=True).for_branch(branch, strict=True).count()
        employee_data = {'active_employees': employee_count}
        monthly_salaries = _decimal_to_float(
            filter_by_branch_strict(EmployeeSalaryPayment.objects
                .filter(tenant=tenant, status='paid', period_start__gte=month_ago), branch, field='employee__branch')
            .annotate(net=F('base_salary') + F('bonus') - F('advances_deducted') - F('deductions'))
            .aggregate(t=Sum('net'))['t'] or 0
        )
        pending_advances = _decimal_to_float(
            filter_by_branch_strict(EmployeeAdvance.objects
                .filter(tenant=tenant, status='pending'), branch, field='employee__branch')
            .aggregate(t=Sum('amount'))['t'] or 0
        )
        employee_data['monthly_salaries'] = monthly_salaries
        employee_data['pending_advances'] = pending_advances
    except Exception:
        pass

    # ── Hard currency info ────────────────────────────────────
    # خزينة العملة الصعبة مركزية — لا تُعرض لمستخدم مربوط بفرع.
    hc_info = {}
    if branch is None and getattr(tenant, 'hard_currency_mode', False):
        try:
            from apps.treasury.models import Treasury
            hc_treasury = Treasury.objects.filter(tenant=tenant, is_hard_currency=True).first()
            hc_info = {
                'enabled': True,
                'currency': tenant.hard_currency or 'USD',
                'exchange_rate': float(tenant.exchange_rate or 1),
                'hc_balance': float(hc_treasury.current_balance) if hc_treasury else 0,
            }
        except Exception:
            pass

    return {
        'mode': 'branch' if branch is not None else 'tenant',
        'branch_name': branch.name if branch is not None else '',
        'period': f"{month_ago} → {now}",
        'currency': tenant.currency or 'SDG',
        'monthly_revenue': monthly_revenue,
        'weekly_revenue': weekly_revenue,
        'monthly_invoice_count': monthly_invoice_count,
        'monthly_purchases': monthly_purchases,
        'monthly_expenses': monthly_expenses,
        # الربح يكشف التكلفة: لا يصل للمساعد إلا لمن يملك صلاحية عرض التكلفة
        **({'gross_profit': round(monthly_revenue - monthly_purchases, 2)} if _can_see_cost(user) else {}),
        'top_selling_items': top_items,
        'low_stock_items': low_stock,
        'top_debtors': top_debtors,
        'employee_data': employee_data,
        'hc_info': hc_info,
    }


# ──────────────────────────────────────────────────────────────
# Business-type awareness & system knowledge
# ──────────────────────────────────────────────────────────────

_BUSINESS_TYPES = {
    'pharmacy': {
        'name_ar': 'صيدلية',
        'persona': (
            'المستخدم صاحب صيدلية أو مديرها. الصيدلية تبيع مباشرة للمستهلك عبر نقطة البيع (POS)، '
            'وتتتبع تواريخ انتهاء الصلاحية وأرقام الدفعات لكل دواء، وقد تستخدم الفوترة عبر شركات التأمين.'
        ),
    },
    'medical-distributor': {
        'name_ar': 'شركة توزيع أدوية',
        'persona': (
            'المستخدم صاحب شركة توزيع أدوية (موزّع بالجملة) أو مديرها. الشركة تبيع بالجملة للصيدليات '
            'المسجلة عبر فواتير مبيعات ومندوبي مبيعات، وليست لديها نقطة بيع (POS).'
        ),
    },
}

_ENTERPRISE_OWNER_PERSONA = (
    'ملاحظة مهمة عن المستخدم الحالي: هو مدير النشاط (مالك الاشتراك) في نسخة المؤسسات متعددة الفروع. '
    'يشرف على كل الفروع وله الحق في أي معلومة عن أي فرع: عملاؤه وموردوه ومناديبه وموظفوه وفواتيره '
    'وأرصدته وخزائنه ومخازنه ومصروفاته. أجب عن أي سؤال عن أي فرع بالأسماء والأرقام الفعلية من الأدوات، '
    'وانسب كل معلومة للفرع الذي تتبعه. للتصفية بين الفروع استعمل حقل الفرع (مثل stock__branch__name '
    'أو branch__name أو customer__branch__name). لا تخلط بيانات فرع بفرع آخر؛ إن تكرر الاسم في أكثر '
    'من فرع فاذكر كل فرع على حدة. قارن بين الفروع عند الطلب ونبّه للفروع المتعثرة.'
)

_BRANCH_USER_PERSONA = (
    'ملاحظة مهمة عن المستخدم الحالي: هو من فريق فرع "{branch}" (مدير فرع أو موظف). له الحق في أي معلومة '
    'عن فرعه: عملاؤه وموردوه ومناديبه وموظفوه وفواتيره وأرصدته وخزائنه ومخازنه ومصروفاته. أجب عن أي '
    'سؤال عن فرعه بالأسماء والأرقام الفعلية من الأدوات. النظام يقصر النتائج على فرعه تلقائياً، فلا تقل '
    'إن شيئاً "محجوب" أو "غير متاح" إلا إذا سأل عن فرع آخر، وحينها وضّح أن بياناته تقتصر على فرعه.'
)


_CAPABILITY_LABELS_AR = {
    'has_expiry_dates': 'تواريخ انتهاء الصلاحية',
    'has_batch_numbers': 'أرقام الدفعات',
    'has_serial_numbers': 'أرقام تسلسلية',
    'has_weight_items': 'أصناف بالوزن',
    'has_services': 'بنود خدمات',
    'has_manufacturing': 'تصنيع ووصفات',
    'has_work_orders': 'أوامر عمل',
    'has_pos': 'نقطة البيع (POS)',
    'has_sales_invoice': 'فواتير مبيعات',
    'has_agents_module': 'مناديب المبيعات',
    'has_drug_classification': 'تصنيف الأدوية',
    'has_item_alternatives': 'بدائل الأصناف',
    'has_expiry_alerts': 'تنبيهات انتهاء الصلاحية',
    'has_branch_stock_lookup': 'استعلام توفر الصنف في المخازن الأخرى',
    'has_insurance_billing': 'الفوترة عبر شركات التأمين',
}

_SYSTEM_KNOWLEDGE = (
    "أنت المساعد الذكي داخل نظام ENJAZ، وهو نظام سحابي متعدد المستأجرين لإدارة المخزون والمبيعات "
    "موجّه لقطاع الأدوية (صيدليات وشركات توزيع أدوية).\n\n"
    "وحدات النظام:\n"
    "- العملاء والموردون: سجلات كاملة مع دفتر حسابات ومدفوعات.\n"
    "- الأصناف: تصنيفات هرمية، وحدات قياس مع معاملات تحويل، دُفعات مع تواريخ انتهاء صلاحية.\n"
    "- المخازن: أرصدة افتتاحية، تحويلات بين المخازن، جرد مخزون، أوامر تصنيع.\n"
    "- المبيعات: فواتير، عروض أسعار، مرتجعات، نقطة بيع (POS)، تسليم مؤجل.\n"
    "- المشتريات: فواتير، طلبات عروض أسعار، أوامر شراء، مرتجعات.\n"
    "- المصروفات: تصنيفات مربوطة بالخزائن.\n"
    "- الخزينة: حسابات نقدية وبنكية، تحويلات بينها، ووضع العملة الصعبة.\n"
    "- الموظفون: سجلات، صرف رواتب، سلف فورية، حوافز وخصومات.\n"
    "- مناديب المبيعات: حسابات بعمولة على الفاتورة أو التحصيل، مع بوابة ذاتية للمندوب.\n"
    "- التقارير: أكثر من 36 تقريراً (مبيعات، مشتريات، مخزون، مصروفات، خزائن، قائمة دخل).\n"
    "- المتجر الإلكتروني: صفحة عامة لكل مشترك مع سلة شراء وجدولة ورمز QR.\n"
    "- بوابة العملاء: روابط وصول سريعة للعملاء لعرض فواتيرهم وكشوف حساباتهم.\n"
    "- الإشعارات الذكية: مخزون منخفض، فاتورة متأخرة، طلب جديد.\n"
    "- النسخ الاحتياطي: نسخ يومية تلقائية لكل مشترك.\n"
    "- الدعم الفني: نظام تذاكر مدمج.\n"
    "- الذكاء الاصطناعي: دردشة ذكية ورؤى يومية.\n\n"
    "إجراءات شائعة (خطوات عامة):\n"
    "- إنشاء فاتورة مبيعات: وحدة المبيعات ← فاتورة جديدة ← اختر العميل والأصناف والكميات ← احفظ وأكد.\n"
    "- إضافة صنف: وحدة الأصناف ← صنف جديد ← حدد التصنيف والوحدة والسعر ← للدواء حدد تاريخ الانتهاء ورقم الدفعة.\n"
    "- جرد المخزون: وحدة المخازن ← عملية جرد ← قارن الكميات الفعلية بالمسجلة ← اعتمد الفروقات.\n"
    "- تحويل بين المخازن: وحدة المخازن ← تحويل ← حدد مخزن المصدر والوجهة والأصناف والكميات.\n"
    "- إنشاء أمر شراء: وحدة المشتريات ← أمر شراء ← اختر المورد والأصناف والكميات.\n"
    "- إضافة مندوب مبيعات: وحدة مناديب المبيعات ← مندوب جديد ← حدد نسبة العمولة.\n"
    "- صرف راتب: وحدة الموظفين ← دفعة راتب ← اختر الموظف والمبلغ والشهر.\n"
    "- إنشاء خزينة: وحدة الخزينة ← خزينة جديدة ← نقدية أو بنكية ← حدد الرصيد الافتتاحي.\n"
    "- تغيير سعر الصرف: من شريط التنقل العلوي ← قائمة اسم النشاط (أيقونة المتجر) أعلى يمين الشاشة ← "
    "\"سعر الصرف\" — يظهر هذا الخيار فقط إذا كان وضع العملة الصعبة مفعّلاً في إعدادات النشاط. "
    "سعر الصرف ليس جزءاً من وحدة الخزينة إطلاقاً ولا يُعدَّل منها.\n\n"
    "حقائق دقيقة عن وضع العملة الصعبة وسعر الصرف (لا تخرج عنها عند الشرح):\n"
    "- تغيير سعر الصرف ليس له أثر رجعي: المعاملات المسجَّلة سابقاً تبقى بسعر الصرف الذي كان سارياً "
    "وقت تسجيلها، والسعر الجديد يُطبَّق فقط على المعاملات الجديدة بعد التغيير.\n"
    "- الموردون: لكل مورد عملة خاصة به (محلية أو عملة صعبة محددة في بياناته). سعر الصرف يؤثر فقط على "
    "مديونية الموردين المسجَّلين بعملة صعبة (معاملاتهم الجديدة تُحوَّل بالسعر الجديد) — مديونية أي "
    "مورد بالعملة المحلية لا تتأثر بتغيير سعر الصرف إطلاقاً.\n"
    "- العملاء: حسابات العملاء في النظام كلها بالعملة المحلية فقط حالياً — لا يوجد عميل \"عملة صعبة\"، "
    "فتغيير سعر الصرف لا يؤثر على أي رصيد أو مديونية عميل بتاتاً.\n"
    "- الأصناف: أي صنف له سعر بالعملة الصعبة (بيع أو تكلفة) يُعاد تسعيره تلقائياً وفوراً عند تغيير سعر "
    "الصرف.\n"
    "- خزائن العملة الصعبة تعرض رصيدها بالعملة الصعبة نفسها (لا يُحوَّل تلقائياً)؛ تحويلات الخزينة "
    "والحسابات البنكية بين عملتين لها سعر صرف خاص بها يُدخَل يدوياً لكل تحويل، وليس مرتبطاً بسعر صرف "
    "النشاط العام.\n"
)

_RESPONSE_RULES = """قواعد الرد الصارمة:
- أجب دائماً بالعربية الفصحى الواضحة، بأسلوب مهني وموجز، ولا تستخدم أي لهجة عامية أو مفردات محلية.
- خاطب المستخدم حسب نوع نشاطه الفعلي المذكور في ملف المشترك: لا تفترض أنه صيدلية إذا كان شركة توزيع أدوية، ولا العكس.
- عند شرح ميزة أو إجراء، اذكر الخطوات على مستوى وحدات النظام المذكورة أعلاه فقط، ولا تخترع أسماء قوائم أو أزرار غير مذكورة.
- استخدم دائماً رمز العملة العربي الموجود في البيانات ولا تُبدّله بعملة أخرى.
- إذا كانت العملة معروفة برمز عربي مثل ج.س أو د.إ فاذكرها بدلاً من رمز العملة الإنجليزي.
- اكتب النص بدون أي تنسيق Markdown: لا نجوم (**) ولا شرطات سفلية ولا علامات # للعناوين.
- استخدم الأرقام والنقاط والعناوين النصية العادية فقط.
- استند إلى الأرقام المُقدَّمة واستنتج منها بشكل منطقي.
- قدّم توصيات عملية قابلة للتنفيذ.
- كن موجزاً، لكن اذكر كل التفاصيل والأسماء والأرقام التي طلبها المستخدم كاملة دون اختصارها.
- لا تخترع أرقاماً أو معلومات: خذها من السياق أو من نتائج الأدوات فقط."""


def _capabilities_summary(tenant) -> str:
    """ملخص عربي للميزات المفعّلة لنوع نشاط هذا المشترك."""
    features = {}
    try:
        features = tenant.business_type.features or {}
    except Exception:
        features = {}

    if not isinstance(features, dict):
        return ''

    enabled = [
        _CAPABILITY_LABELS_AR[k]
        for k, v in features.items()
        if v and k in _CAPABILITY_LABELS_AR
    ]
    return '، '.join(enabled) if enabled else ''


def _build_tenant_profile(tenant, user=None) -> str:
    """نص عربي يصف المشترك (النشاط، الباقة، العملة، الميزات المفعّلة)."""
    bt = getattr(tenant, 'business_type', None)
    slug = getattr(bt, 'slug', '') or 'pharmacy'
    name_ar = getattr(bt, 'name_ar', '') or _BUSINESS_TYPES.get(slug, {}).get('name_ar', 'صيدلية')
    persona = _BUSINESS_TYPES.get(slug, _BUSINESS_TYPES['pharmacy'])['persona']

    try:
        plan_label = tenant.get_subscription_plan_display()
    except Exception:
        plan_label = tenant.subscription_plan

    try:
        version_label = tenant.get_version_type_display()
    except Exception:
        version_label = tenant.version_type

    cur = (tenant.currency or 'SDG').strip().upper()
    cur_label = CURRENCY_AR.get(cur, cur)

    caps = _capabilities_summary(tenant)

    lines = [
        'ملف المشترك الحالي:',
        f'  • اسم النشاط: {tenant.name}',
        f'  • نوع النشاط: {name_ar}',
        f'  • {persona}',
        f'  • الباقة: {plan_label}',
        f'  • نسخة النظام: {version_label}',
        f'  • العملة: {cur_label}',
    ]
    if tenant.country:
        lines.append(f'  • الدولة: {tenant.country}')
    if caps:
        lines.append(f'  • الميزات المفعّلة: {caps}')

    profile = '\n'.join(lines)
    if _is_enterprise_owner(tenant, user):
        profile = f"{profile}\n\n{_ENTERPRISE_OWNER_PERSONA}"
    elif _user_branch(user) is not None:
        profile = f"{profile}\n\n{_BRANCH_USER_PERSONA.format(branch=_user_branch(user).name)}"
    return profile


_DATA_ACCESS_RULES = """الوصول إلى البيانات (مهم جداً):
- لديك أدوات استعلام مباشر عن كل بيانات النشاط: list_entities (أنواع البيانات)، describe_entity (حقول نوع معيّن)، query_data (استعلام وتصفية وترتيب وإجماليات وتجميع).
- ملخص البيانات في أول المحادثة مختصر عمداً. لأي سؤال عن بيانات (عميل، مورد، مندوب، موظف، فاتورة، رصيد، صنف، مخزون، خزينة، مصروف، فرع، مبيعات فترة...) استعمل الأدوات واجلب الإجابة الفعلية قبل أن تجيب.
- ممنوع أن تقول "لا تتوفر لدي بيانات" أو "لا أعرف" أو "لا أستطيع الوصول" قبل أن تجرّب الاستعلام. إن لم يعطِ استعلامك نتيجة فعدّله وجرّب مرة أخرى (مثلاً ابحث بالاسم بـ contains، أو غيّر الحقل، أو استدعِ describe_entity). لا تقل إن المعلومة غير موجودة إلا إذا استعلمت فعلاً وكانت النتيجة فارغة، وقل حينها ما بحثت عنه.
- أنت لا تحتاج إذناً: كل ما تصل إليه الأدوات مسموح للمستخدم الحالي. والنظام يقيّد النتائج تلقائياً بنطاقه.
- الأرصدة: رصيد العميل = مجموع amount في customer_ledger لهذا العميل (الموجب = مستحق على العميل). رصيد المورد = مجموع amount في supplier_ledger (الموجب = مستحق للمورد). المبيعات الفعلية: فواتير sale_invoices بحالات confirmed و partially_returned و returned.
- لا تعرض معرّفات داخلية (id) للمستخدم ما لم يطلبها. اعرض الأسماء والأرقام بوضوح، وقدّم تحليلاً وتوصيات عند الحاجة.
"""


def _build_system_prompt(tenant, user=None, with_tools=False) -> str:
    """يبني system prompt واعٍ بنوع نشاط المشترك ودور المستخدم الحالي."""
    profile = _build_tenant_profile(tenant, user)
    prompt = f"{_SYSTEM_KNOWLEDGE}\n\n{profile}\n\n{_RESPONSE_RULES}"
    if with_tools:
        prompt += f"\n\n{_DATA_ACCESS_RULES}"
    return prompt


def _build_owner_context_message(ctx: dict) -> str:
    """سياق مدير النشاط: تفاصيل كل فرع على حدة (كل فرع في قسم مستقل)."""
    cur = str(ctx.get('currency', '')).strip().upper()
    cur_label = CURRENCY_AR.get(cur, cur)
    branches = ctx.get('branches', [])
    m = lambda v: f"{v:,.0f} {cur_label}"
    lines = [f"📊 بيانات فروع المؤسسة ({ctx['period']}) — العملة: {cur_label}"]
    if not branches:
        lines.append("  • لا توجد فروع نشطة بعد.")
    else:
        lines.append(f"  • عدد الفروع النشطة: {len(branches)}")
        lines.append(f"  • إجمالي إيرادات المؤسسة: {m(sum(b['revenue'] for b in branches))}")
        lines.append(f"  • إجمالي المشتريات: {m(sum(b['purchases'] for b in branches))}")
        lines.append(f"  • إجمالي المصروفات: {m(sum(b['expenses'] for b in branches))}")
        lines.append(f"  • إجمالي مديونية العملاء: {m(sum(b['receivables'] for b in branches))}")
        lines.append(f"  • إجمالي مستحقات الموردين: {m(sum(b['payables'] for b in branches))}")
    for b in branches:
        lines.append(f"\n🏬 الفرع: {b['name']}" + (' (الفرع الافتراضي)' if b['is_default'] else '') + ':')
        info = [x for x in (f"رمز {b['code']}" if b['code'] else '', b['address'], f"هاتف {b['phone']}" if b['phone'] else '') if x]
        if info:
            lines.append(f"  • بيانات الفرع: {' — '.join(info)}")
        lines.append(f"  • مدير الفرع: {b['manager'] or 'غير معيّن'}")
        if b['stocks']:
            lines.append(f"  • المخازن: {'، '.join(b['stocks'])}")
        lines.append(f"  • إيرادات آخر 30 يوماً: {m(b['revenue'])} (الشهر السابق: {m(b['prev_revenue'])}) — "
                     f"آخر 7 أيام: {m(b['weekly_revenue'])} — اليوم: {m(b['today_revenue'])}")
        lines.append(f"  • عدد الفواتير: {b['invoices']} — مرتجعات مبيعات مؤكدة: {m(b['returns'])}")
        lines.append(f"  • مشتريات: {m(b['purchases'])} — مصروفات: {m(b['expenses'])}")
        if b['expense_by_category']:
            lines.append("  • أكبر بنود المصروفات: " + '، '.join(
                f"{e['category']} {m(e['total'])}" for e in b['expense_by_category']))
        lines.append(f"  • مديونية العملاء: {m(b['receivables'])} — مستحقات الموردين: {m(b['payables'])}")
        if b.get('stock_value') is not None:
            lines.append(f"  • قيمة المخزون بسعر التكلفة: {m(b['stock_value'])}")
        lines.append(f"  • أصناف تحت الحد الأدنى: {b['low_stock_count']}")
        for i in b['low_stock_items']:
            lines.append(f"      - {i['item']}: {i['current']:.0f} (الحد {i['min']:.0f}) — {i['stock']}")
        if b['top_items']:
            lines.append("  • أكثر الأصناف مبيعاً: " + '، '.join(
                f"{i['name']} ({i['qty']:.0f} وحدة / {m(i['revenue'])})" for i in b['top_items']))
        if b['top_customers']:
            lines.append("  • أكبر العملاء شراءً: " + '، '.join(
                f"{c['name']} ({m(c['revenue'])})" for c in b['top_customers']))
        if b['top_debtors']:
            lines.append("  • أعلى أرصدة العملاء: " + '، '.join(
                f"{d['name']} ({m(d['balance'])})" for d in b['top_debtors']))
        if b['top_creditors']:
            lines.append("  • أعلى مستحقات الموردين: " + '، '.join(
                f"{d['name']} ({m(d['balance'])})" for d in b['top_creditors']))
        lines.append(f"  • العملاء ({b['customers_count']}): " + ('، '.join(b['customer_names']) or '—'))
        lines.append(f"  • الموردون ({b['suppliers_count']}): " + ('، '.join(b['supplier_names']) or '—'))
        lines.append("  • المناديب: " + ('، '.join(b['agents']) or '—'))
        if b['employees']:
            lines.append("  • الموظفون: " + '، '.join(
                f"{e['name']}" + (f" ({e['position']})" if e['position'] else '') + f" راتب {m(e['salary'])}"
                for e in b['employees']))
        if b['users']:
            lines.append("  • مستخدمو النظام: " + '، '.join(f"{u['name']} ({u['role']})" for u in b['users']))
        if b['treasuries']:
            lines.append("  • الخزائن: " + '، '.join(f"{t['name']} {t['balance']:,.2f}" for t in b['treasuries']))
    if ctx.get('top_selling_items'):
        lines.append("\n🏆 أكثر المنتجات مبيعاً على مستوى المؤسسة:")
        for i in ctx['top_selling_items']:
            lines.append(f"  • {i['name']}: {i['qty']:.0f} وحدة / {m(i['revenue'])}")
    return "\n".join(lines)


def _build_context_message(context: dict) -> str:
    """Format business context as a readable Arabic text block."""
    ctx = context
    if ctx.get('mode') == 'owner_overview':
        return _build_owner_context_message(ctx)
    cur = str(ctx.get('currency', '')).strip().upper()
    cur_label = CURRENCY_AR.get(cur, cur)
    scope = f" — فرع {ctx['branch_name']}" if ctx.get('branch_name') else ''
    lines = [
        f"📊 بيانات الأعمال ({ctx['period']}){scope} — العملة: {cur_label}",
        f"  • إيرادات الشهر: {ctx['monthly_revenue']:,.0f} {cur_label}",
        f"  • إيرادات الأسبوع: {ctx['weekly_revenue']:,.0f} {cur_label}",
        f"  • عدد الفواتير: {ctx['monthly_invoice_count']}",
        f"  • مشتريات الشهر: {ctx['monthly_purchases']:,.0f} {cur_label}",
        f"  • مصروفات الشهر: {ctx['monthly_expenses']:,.0f} {cur_label}",
    ]
    if 'gross_profit' in ctx:
        lines.append(f"  • إجمالي الربح: {ctx['gross_profit']:,.0f} {cur_label}")

    if ctx['top_selling_items']:
        lines.append("\n🏆 أكثر المنتجات مبيعاً:")
        for i in ctx['top_selling_items']:
            lines.append(f"  • {i['name']}: {i['qty']:.0f} وحدة / {i['revenue']:,.0f} {cur_label}")

    if ctx['low_stock_items']:
        lines.append("\n⚠️ منتجات تحت الحد الأدنى:")
        for i in ctx['low_stock_items']:
            lines.append(f"  • {i['item']}: {i['current']:.0f} متبقي (الحد: {i['min']:.0f}) — {i['stock']}")

    if ctx['top_debtors']:
        lines.append("\n💳 أعلى أرصدة العملاء:")
        for d in ctx['top_debtors']:
            lines.append(f"  • {d['name']}: {d['balance']:,.0f} {cur_label}")

    emp = ctx.get('employee_data', {})
    if emp:
        lines.append(f"\n👥 الموظفون: {emp.get('active_employees', 0)} موظف نشط")
        if emp.get('monthly_salaries'):
            lines.append(f"  • رواتب مدفوعة هذا الشهر: {emp['monthly_salaries']:,.0f} {cur_label}")
        if emp.get('pending_advances'):
            lines.append(f"  • سلف معلقة: {emp['pending_advances']:,.0f} {cur_label}")

    hc = ctx.get('hc_info', {})
    if hc.get('enabled'):
        hc_cur = str(hc.get('currency', '')).strip().upper()
        hc_label = CURRENCY_AR.get(hc_cur, hc_cur)
        lines.append(f"\n💱 وضع العملة الصعبة: مفعّل — {hc_label}")
        lines.append(f"  • سعر الصرف الحالي: 1 {hc_label} = {hc.get('exchange_rate', 1):,.2f} {cur_label}")
        lines.append(f"  • رصيد خزينة {hc_label}: {hc.get('hc_balance', 0):,.2f} {hc_label}")

    return "\n".join(lines)


# ──────────────────────────────────────────────────────────────
# Public API — Chat
# ──────────────────────────────────────────────────────────────

def chat(user_message: str, history: list, tenant, user=None) -> str:
    """
    Handle a user chat message.
    history: list of {"role": "user"|"assistant", "content": str}
    Returns the assistant reply string.
    """
    context = collect_business_context(tenant, user)
    context_text = (_build_context_message(context)
                    + "\n\n(هذا ملخص مختصر فقط. للتفاصيل الكاملة وأي سؤال آخر استعمل أدوات الاستعلام.)")

    messages = [
        {"role": "system", "content": _build_system_prompt(tenant, user, with_tools=True)},
        {"role": "user", "content": context_text},
        {"role": "assistant", "content": "حسناً، لديّ ملخص البيانات وأدوات الاستعلام. كيف يمكنني مساعدتك؟"},
    ]

    # Append trimmed history (last 10 turns to stay within token budget)
    for turn in history[-10:]:
        if (isinstance(turn, dict) and turn.get("role") in ("user", "assistant")
                and isinstance(turn.get("content"), str) and turn["content"].strip()):
            messages.append({"role": turn["role"], "content": turn["content"]})

    messages.append({"role": "user", "content": user_message})

    from apps.ai.data_tools import TOOL_SCHEMAS, run_tool
    return _call_deepseek(
        messages, max_tokens=1500, tools=TOOL_SCHEMAS,
        tool_runner=lambda name, args: run_tool(name, args, tenant, user),
    )


# ──────────────────────────────────────────────────────────────
# Public API — Daily Insights
# ──────────────────────────────────────────────────────────────

# شكل نقاط النصائح: تُعرض في شريط من سطرين فقط، فتُطلب قصيرة وبلا مقدمات (وإلا قُصّت في الواجهة).
_TIP_FORMAT_RULES = (
    "اكتب كل نقطة في سطر مستقل، جملة واحدة قصيرة لا تتجاوز 120 حرفاً، بلا ترقيم ولا عناوين ولا مقدمة "
    "ولا «فرضية عمل»؛ ابدأ مباشرة بالنصيحة أو الملاحظة."
)


def generate_daily_insights(tenant, user=None) -> str:
    """
    Generate a concise Arabic business health summary for the dashboard widget.
    """
    context = collect_business_context(tenant, user)
    context_text = _build_context_message(context)

    if _is_enterprise_owner(tenant, user):
        instruction = (
            "بناءً على بيانات الفروع أعلاه، اكتب نصائح إدارية موجزة (5 نقاط كحد أقصى): "
            "قارن أداء الفروع ببعضها، نبّه لفرع يحتاج متابعة (مبيعات متراجعة عن الشهر السابق، "
            "مخزون منخفض، مديونيات مرتفعة، فرع بلا مدير)، واقترح قراراً إدارياً مناسباً. "
            + _TIP_FORMAT_RULES
        )
    else:
        instruction = (
            "بناءً على هذه البيانات، اكتب تقرير صحة أعمال يومي موجز (5 نقاط كحد أقصى) "
            "يشمل: أبرز إنجاز، أبرز تحذير، وتوصية واحدة عملية فورية. "
            + _TIP_FORMAT_RULES
        )

    messages = [
        {"role": "system", "content": _build_system_prompt(tenant, user)},
        {"role": "user", "content": f"{context_text}\n\n{instruction}"},
    ]

    return _call_deepseek(messages, max_tokens=400)


# ──────────────────────────────────────────────────────────────
# Public API — Smart Notification Analysis
# ──────────────────────────────────────────────────────────────

# ──────────────────────────────────────────────────────────────
# Public API — Smart Import Header Mapping
# ──────────────────────────────────────────────────────────────

def match_category_name(written_name: str, existing_names: list) -> str | None:
    """
    Use AI to find the closest existing category name for a written name that
    didn't match exactly.

    Returns the matched name from existing_names, or None (caller should create new).
    Falls back to None if AI is unavailable.
    """
    if not existing_names:
        return None

    api_key = settings.DEEPSEEK_API_KEY
    if not api_key or current_ai_paused.get():
        return None

    names_text = "، ".join(f'"{n}"' for n in existing_names[:60])

    prompt = (
        f'اسم التصنيف في الملف: "{written_name}"\n'
        f'التصنيفات الموجودة في النظام: {names_text}\n\n'
        'هل يطابق اسم الملف أياً من التصنيفات الموجودة (مع مراعاة الأخطاء الإملائية والاختصارات والاختلافات البسيطة)؟\n'
        'إذا نعم: اكتب الاسم الدقيق من القائمة فقط بدون أي نص آخر.\n'
        'إذا لا: اكتب كلمة "جديد" فقط.'
    )

    messages = [
        {"role": "system", "content": "أنت نظام مطابقة أسماء دقيق. أجب بالاسم الدقيق من القائمة أو بكلمة 'جديد' فقط، بدون أي نص إضافي."},
        {"role": "user", "content": prompt},
    ]

    try:
        result = _call_deepseek(messages, max_tokens=60).strip().strip('"').strip("'")
    except Exception:
        return None

    if not result or result == 'جديد':
        return None

    if result in existing_names:
        return result

    result_lower = result.lower()
    for name in existing_names:
        if name.lower() == result_lower:
            return name

    return None


def smart_map_headers(actual_headers: list, field_schema: list) -> dict:
    """
    Use AI to semantically map actual file column headers to expected field names.

    field_schema: list of {"field": str, "description": str, "required": bool}
    Returns: {actual_header: canonical_field_name}
    Falls back to empty dict if AI is unavailable or response is unparseable.
    """
    if not actual_headers:
        return {}

    api_key = settings.DEEPSEEK_API_KEY
    if not api_key or current_ai_paused.get():
        return {}

    schema_lines = "\n".join(
        f'- {f["field"]}: {f["description"]}{"  (مطلوب)" if f.get("required") else ""}'
        for f in field_schema
    )
    headers_text = "، ".join(f'"{h}"' for h in actual_headers if h)

    prompt = (
        f"أعمدة الملف المرفوع: {headers_text}\n\n"
        f"الحقول المتوقعة:\n{schema_lines}\n\n"
        "عيّن كل عمود إلى الحقل الأنسب دلالياً (المعنى وليس التطابق الحرفي).\n"
        "أجب بـ JSON فقط بلا أي نص إضافي، بالشكل:\n"
        '{"اسم العمود في الملف": "اسم_الحقل", ...}\n'
        "إذا لم يتطابق عمود مع أي حقل، لا تُدرجه."
    )

    messages = [
        {"role": "system", "content": "أنت نظام تعيين أعمدة بيانات. أجب بـ JSON صحيح فقط بلا مقدمة أو شرح."},
        {"role": "user", "content": prompt},
    ]

    raw = _call_deepseek(messages, max_tokens=400)

    try:
        json_match = __import__('re').search(r'\{[^{}]*\}', raw, __import__('re').DOTALL)
        if json_match:
            mapping = json.loads(json_match.group())
            valid_fields = {f["field"] for f in field_schema}
            header_set = set(actual_headers)
            return {
                k: v
                for k, v in mapping.items()
                if isinstance(k, str) and isinstance(v, str)
                and v in valid_fields
                and k in header_set
            }
    except (json.JSONDecodeError, AttributeError, TypeError):
        logger.warning("smart_map_headers: failed to parse AI response: %s", raw[:200])

    return {}


def _ask_json(system: str, prompt: str, max_tokens: int = 800, timeout: float = 15):
    """
    سؤال يجب أن يكون جوابه JSON (وضع JSON في DeepSeek، حرارة 0، محاولة واحدة بمهلة قصيرة).
    يرجع الكائن المفكوك أو None عند غياب المفتاح أو أي فشل — المستدعي يكمل بدونه دائماً.
    """
    if not settings.DEEPSEEK_API_KEY:
        return None
    payload = {
        "model": settings.DEEPSEEK_MODEL,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    try:
        message, error = _post_deepseek(payload, timeout=timeout, attempts=1)
    except Exception as exc:   # لا يجوز أن يوقف الذكاء الاصطناعي عملية استيراد
        logger.warning("DeepSeek JSON call failed: %s", exc)
        return None
    if error:
        return None
    raw = (message.get("content") or "").strip()
    raw = __import__('re').sub(r'^```(?:json)?|```$', '', raw).strip()
    try:
        return json.loads(raw)
    except ValueError:
        logger.warning("DeepSeek JSON parse failed: %s", raw[:200])
        return None


def smart_map_columns(columns: list, field_schema: list) -> dict:
    """
    تعيين أعمدة ملف (من أي نظام) إلى حقول النظام بالمعنى، اعتماداً على العنوان وعيّنة من القيم.

    columns: [{"index": int, "header": str, "samples": [str, ...]}]
    field_schema: [{"field": str, "description": str, "required": bool}]
    Returns: {column_index: field} — حقل واحد لكل عمود، والأعمدة غير المفهومة لا تُدرج.
    """
    if not columns or not field_schema:
        return {}
    fields_text = "\n".join(
        f'- {f["field"]}: {f["description"]}{" (مطلوب)" if f.get("required") else ""}' for f in field_schema
    )
    columns_text = "\n".join(
        f'- index {c["index"]}: العنوان "{c["header"]}" — أمثلة: {" | ".join(c.get("samples", [])[:5]) or "لا يوجد"}'
        for c in columns
    )
    prompt = (
        "ملف منتجات/بيانات مصدَّر من نظام آخر. عيّن كل عمود إلى حقل نظامنا المناسب بالمعنى، "
        "معتمداً على العنوان والقيم معاً (العناوين قد تكون عربية أو إنجليزية أو مختصرة أو بلهجة).\n\n"
        f"حقول نظامنا:\n{fields_text}\n\nأعمدة الملف:\n{columns_text}\n\n"
        "قواعد: لا تعيّن حقلاً لأكثر من عمود إلا عند الضرورة القصوى. العمود الذي لا يناسب أي حقل اجعل حقله null. "
        "أعمدة الحد الأدنى/الأقصى للمخزون أو حد إعادة الطلب كميات وليست أسعاراً، فلا تعيّنها لحقل سعر. "
        "لا تخمّن: إن لم تكن واثقاً اجعل الحقل null.\n"
        'أجب بـ JSON فقط بالشكل: {"columns": [{"index": 0, "field": "name"}, {"index": 1, "field": null}]}'
    )
    data = _ask_json("أنت خبير ترحيل بيانات بين الأنظمة المحاسبية وأنظمة المخزون. أجب بـ JSON صحيح فقط.",
                     prompt, max_tokens=900, timeout=15)
    if not isinstance(data, dict):
        return {}
    valid_fields = {f["field"] for f in field_schema}
    valid_indexes = {c["index"] for c in columns}
    result = {}
    for entry in data.get("columns") or []:
        if not isinstance(entry, dict):
            continue
        idx, field = entry.get("index"), entry.get("field")
        if isinstance(idx, int) and idx in valid_indexes and field in valid_fields:
            result[idx] = field
    return result


def match_category_names_batch(written_names: list, existing_names: list) -> dict:
    """
    مطابقة دفعة من أسماء التصنيفات المكتوبة في ملف مع تصنيفات النظام في استدعاء واحد.
    Returns: {written_name: existing_name} للأسماء التي لها مقابل مؤكد فقط.
    """
    if not written_names or not existing_names:
        return {}
    prompt = (
        f"تصنيفات نظامنا: {json.dumps(existing_names[:150], ensure_ascii=False)}\n"
        f"تصنيفات مكتوبة في ملف العميل: {json.dumps(written_names[:150], ensure_ascii=False)}\n\n"
        "لكل تصنيف من الملف: إن كان يعني نفس أحد تصنيفات نظامنا (مرادف، اختصار، خطأ إملائي، مفرد/جمع، "
        "عربي/إنجليزي) فاكتب الاسم الدقيق من تصنيفات نظامنا، وإلا null. لا تطابق تصنيفين مختلفين في المعنى.\n"
        'أجب بـ JSON فقط: {"matches": {"اسم من الملف": "اسم من نظامنا أو null"}}'
    )
    data = _ask_json("أنت نظام مطابقة أسماء دقيق. أجب بـ JSON صحيح فقط.", prompt, max_tokens=1200, timeout=12)
    matches = (data or {}).get("matches") if isinstance(data, dict) else None
    if not isinstance(matches, dict):
        return {}
    existing = {n.strip().lower(): n for n in existing_names}
    written = set(written_names)
    return {k: existing[v.strip().lower()] for k, v in matches.items()
            if k in written and isinstance(v, str) and v.strip().lower() in existing}


def suggest_product_categories(products: list, category_names: list) -> dict:
    """
    اقتراح تصنيف لمنتجات بلا تصنيف من اسمها، من بين تصنيفات معروفة فقط.
    products: [{"key": str, "name": str}] (حتى 80 في الاستدعاء)
    Returns: {key: category_name}
    """
    if not products or not category_names:
        return {}
    items = [{"key": str(p["key"]), "name": str(p["name"])[:120]} for p in products[:80]]
    prompt = (
        f"التصنيفات المتاحة: {json.dumps(category_names[:150], ensure_ascii=False)}\n"
        f"المنتجات: {json.dumps(items, ensure_ascii=False)}\n\n"
        "اختر لكل منتج التصنيف الأنسب من التصنيفات المتاحة فقط بناءً على اسمه. "
        "إن لم يناسبه أي تصنيف بوضوح فاجعل قيمته null.\n"
        'أجب بـ JSON فقط: {"suggestions": {"key": "اسم التصنيف أو null"}}'
    )
    data = _ask_json("أنت خبير تصنيف منتجات المتاجر والصيدليات. أجب بـ JSON صحيح فقط.",
                     prompt, max_tokens=1800, timeout=20)
    suggestions = (data or {}).get("suggestions") if isinstance(data, dict) else None
    if not isinstance(suggestions, dict):
        return {}
    names = {n.strip().lower(): n for n in category_names}
    keys = {i["key"] for i in items}
    return {k: names[v.strip().lower()] for k, v in suggestions.items()
            if k in keys and isinstance(v, str) and v.strip().lower() in names}


def enrich_notification(notification_type: str, raw_message: str, tenant, user=None) -> str:
    """
    Given a raw notification message (e.g., "المخزون منخفض لمنتج X"),
    return an AI-enriched version with context and actionable advice.
    """
    context = collect_business_context(tenant, user)
    context_text = _build_context_message(context)

    prompt = (
        f"الإشعار الأصلي: {raw_message}\n\n"
        f"{context_text}\n\n"
        "اكتب رسالة إشعار محسّنة (3 أسطر كحد أقصى) تتضمن: "
        "توصيفاً دقيقاً للمشكلة، وتوصية فورية واحدة."
    )

    messages = [
        {"role": "system", "content": _build_system_prompt(tenant, user)},
        {"role": "user", "content": prompt},
    ]

    return _call_deepseek(messages, max_tokens=200)


# ──────────────────────────────────────────────────────────────
# Public API — Marketing Social Media Post Generation
# ──────────────────────────────────────────────────────────────

_MARKETING_FEATURES_REFERENCE = (
    "حقائق عن نظام ENJAZ يجب الاستناد إليها فقط، دون اختراع أي ميزة أو رقم غير مذكور هنا. "
    "استخدم اسم \"ENJAZ\" في نص المنشور:\n"
    "- نظام سحابي مخصص لإدارة الصيدليات (مخزون ومبيعات)، بواجهة عربية كاملة من الأساس، وليست مترجمة.\n"
    "- يدعم صيدلية واحدة بمخزن واحد، أو مخازن متعددة، أو فروعاً متعددة (حتى عشرين فرعاً)، بنفس السهولة.\n"
    "- نسخة احتياطية يومية تلقائية لبيانات كل مشترك، مع عزل تام لبياناته عن أي مشترك آخر.\n"
    "- نقطة بيع سريعة (POS)، فواتير، عروض أسعار، مرتجعات، وتسليم مؤجل.\n"
    "- إدارة مشتريات كاملة: طلبات عروض أسعار، أوامر شراء، مرتجعات مشتريات.\n"
    "- إدارة مخازن: أرصدة افتتاحية، تحويلات بين المخازن، جرد مخزون، تتبع تواريخ الصلاحية والدُفعات لكل دواء.\n"
    "- متجر إلكتروني عام مجاني مع كل باقة، بسلة شراء وصفحة مستقلة لكل مشترك.\n"
    "- بوابة عميل: رابط خاص لكل عميل يعرض فواتيره وكشف حسابه.\n"
    "- ذكاء اصطناعي مدمج: دردشة ذكية ورؤى يومية تلقائية عن أداء العمل.\n"
    "- إشعارات ذكية تلقائية (مخزون منخفض، فاتورة متأخرة، طلب جديد).\n"
    "- أكثر من 27 تقريراً: مبيعات، مشتريات، مخزون، مصروفات، خزائن، قائمة الدخل.\n"
    "- إدارة مصروفات وخزائن (نقدية وبنكية) مع تحويلات بينها.\n"
    "- نظام صلاحيات دقيق: 23 قسماً و151 صلاحية، وسجل نشاط كامل لكل عملية.\n"
    "- دعم فني عبر نظام تذاكر مدمج.\n"
    "- تجربة مجانية لمدة 14 يوماً، بدون التزام."
)

_MARKETING_CATEGORY_GUIDANCE = {
    'comprehensive': 'منشور شامل يلخّص أهم ميزات النظام في فقرة واحدة متماسكة، دون أن يتحول لقائمة.',
    'problem': 'يبدأ من مشكلة يومية حقيقية يعيشها صاحب صيدلية (دفاتر ورقية، جرد يدوي، حسابات خاطئة، أدوية منتهية الصلاحية تُكتشف متأخراً...)، ثم يشير لكيف يحل النظام هذه المشكلة تحديداً.',
    'feature': 'يشرح ميزة واحدة فقط من ميزات النظام بعمق، لا أكثر من ميزة في نفس المنشور.',
    'business_type': 'موجّه لأحد أنماط الصيدليات التالية تحديداً: صيدلية مستقلة (محل واحد)، أو سلسلة صيدليات متعددة الفروع، أو موزّع أدوية بالجملة. اختر نمطاً واحداً واجعل المنشور خاصاً به.',
    'trust': 'يعالج هاجس الأمان أو الثقة في نظام سحابي: حماية البيانات، النسخ الاحتياطي، العزل بين المشتركين، الصلاحيات.',
    'objection': 'يطرح اعتراضاً واقعياً يقوله صاحب صيدلية مثل "معقد وما عندي وقت أتعلمه" أو "عندي نظام قديم شغال"، ثم يرد عليه بإجابة مقنعة وصادقة.',
    'tip': 'نصيحة عملية مفيدة بذاتها لصاحب أي صيدلية، مع ربط خفيف بكيف يسهّل النظام تطبيقها.',
    'comparison': 'يقارن بين طريقة عمل تقليدية (دفتر ورقي، إكسل، برنامج قديم، الذاكرة) وبين نظام إدارة حقيقي مثل ENJAZ.',
    'cta': 'دعوة مباشرة وصريحة لبدء التجربة المجانية لمدة 14 يوماً، بدون وعود مبالغ فيها.',
    'engagement': 'سؤال حقيقي يدفع القارئ للتعليق والمشاركة، دون ذكر مباشر للنظام في بداية المنشور، ويمكن ذكره بخفة في النهاية أو عدم ذكره إطلاقاً.',
    'sudan_context': 'يتحدث عن واقع أصحاب الصيدليات في السودان تحديداً: إدارة العمل عن بُعد، النزوح بين المدن، تعدد الفروع الجغرافي، أو تذبذب العملة — دون المبالغة أو افتراض معلومات غير مؤكدة.',
}


def generate_marketing_post(category: str, topic_hint: str = '', existing_posts: list | None = None) -> str:
    """
    Generate ONE ready-to-publish Arabic (Modern Standard Arabic) social media
    post about ENJAZ itself, for the given marketing category.

    `existing_posts` (optional): content of posts already saved in this same
    category, used to steer the model away from repeating an idea or phrasing
    that's already in the bank. This is a best-effort nudge, not a guarantee —
    callers should still run the result through `find_similar_post()`.

    Used by the platform admin "Marketing / Social Posts" screen — this is
    platform-level content generation, unrelated to any tenant's business data.
    """
    guidance = _MARKETING_CATEGORY_GUIDANCE.get(category, _MARKETING_CATEGORY_GUIDANCE['feature'])

    hint_line = f'\nموضوع أو زاوية مقترحة من طلب المستخدم: {topic_hint}\n' if topic_hint.strip() else ''

    existing_block = ''
    if existing_posts:
        sample = existing_posts[:15]
        numbered = "\n".join(f"{i+1}. {text}" for i, text in enumerate(sample))
        existing_block = (
            "\nمنشورات موجودة بالفعل في نفس هذا التصنيف — لا تكرر نفس الفكرة أو الزاوية أو الصياغة "
            f"الموجودة في أي منها، واكتب شيئاً مختلفاً عنها بوضوح:\n{numbered}\n"
        )

    prompt = (
        f"{_MARKETING_FEATURES_REFERENCE}\n\n"
        f"اكتب منشوراً واحداً فقط لوسائل التواصل الاجتماعي (فيسبوك أو إنستقرام) للترويج لنظام ENJAZ.\n"
        f"نوع المنشور المطلوب: {guidance}"
        f"{hint_line}"
        f"{existing_block}\n"
        "قواعد إلزامية:\n"
        "- اكتب بالعربية الفصحى فقط، بدون أي لهجة عامية.\n"
        "- طول المنشور بين 4 و5 أسطر (حوالي 45 إلى 70 كلمة)، فقرة واحدة متصلة بدون عناوين أو نقاط.\n"
        "- لا تخترع أي رقم أو ميزة أو إحصائية غير مذكورة في قائمة الحقائق أعلاه.\n"
        "- لا تذكر أي عميل حقيقي أو شهادة عميل، فالنظام في مرحلة اكتساب أول عملائه.\n"
        "- بدون مصطلحات تقنية معقدة، وبدون صياغة شعرية أو إنشائية مبالغ فيها.\n"
        "- اكتب نص المنشور فقط، دون أي مقدمة أو شرح أو علامات اقتباس حول النص."
    )

    messages = [
        {
            "role": "system",
            "content": (
                "أنت كاتب محتوى تسويقي محترف يكتب بالعربية الفصحى فقط. "
                "تكتب منشورات تسويقية قصيرة ومقنعة بدون مبالغة أو ادعاءات غير مؤكدة، "
                "وتحرص دائماً على ألا يكرر أي منشور جديد فكرة أو صياغة منشور سابق."
            ),
        },
        {"role": "user", "content": prompt},
    ]

    return _call_deepseek(messages, max_tokens=350)


def find_similar_post(text: str, existing_posts: list, threshold: float = 0.72):
    """
    Safety-net duplicate check: compares `text` against each string in
    `existing_posts` using a plain character-based similarity ratio, and
    returns the closest match if it's at or above `threshold` (0..1).

    Returns None if nothing is close enough. This is a blunt, dependency-free
    check meant to catch near-duplicate AI output the prompt-level steering
    missed — not a semantic/meaning-based comparison.
    """
    import difflib

    best_match = None
    best_ratio = 0.0
    for other in existing_posts:
        ratio = difflib.SequenceMatcher(None, text, other).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_match = other

    if best_match and best_ratio >= threshold:
        return {'content': best_match, 'ratio': round(best_ratio, 2)}
    return None


# ──────────────────────────────────────────────────────────────
# Public API — Catalog ingestion (heterogeneous price-list extraction)
# ──────────────────────────────────────────────────────────────

_DRUG_EXTRACTION_FIELDS = ('name', 'generic_name', 'dosage_form', 'strength', 'manufacturer', 'barcode')


def extract_drug_rows_batch(rows: list, batch_size: int = 20) -> list:
    """
    Extracts structured drug fields from a batch of raw price-list row dicts,
    in ONE AI call per batch (not per row) — mirrors the existing
    smart_map_headers/match_category_name "one call per unit of work" pattern
    so ingesting thousands of rows doesn't mean thousands of HTTP calls.

    Handles supplier files that only have a free-text name column (no
    dedicated strength/dosage_form columns) by explicitly asking the model
    to infer those from the name text.

    Returns a list aligned by index to `rows`, each element a dict with keys
    from _DRUG_EXTRACTION_FIELDS (missing/unparseable = ''). On total failure
    for a chunk, its rows come back as empty dicts (caller marks them
    needs_review) rather than raising.
    """
    if not rows:
        return []

    api_key = settings.DEEPSEEK_API_KEY
    if not api_key or current_ai_paused.get():
        return [{} for _ in rows]

    results: list = []
    for start in range(0, len(rows), batch_size):
        chunk = rows[start:start + batch_size]
        results.extend(_extract_drug_chunk(chunk))
    return results


def _extract_drug_chunk(chunk: list, retry: bool = True) -> list:
    compact_rows = [
        {str(k): ('' if v is None else str(v)) for k, v in row.items()}
        for row in chunk
    ]
    prompt = (
        "هذه صفوف من قائمة أسعار أدوية من مورّد، بأعمدة قد تكون غير مكتملة:\n"
        f"{json.dumps(compact_rows, ensure_ascii=False)}\n\n"
        "استخرج لكل صف الحقول التالية: name (الاسم التجاري)، generic_name (الاسم العلمي/المادة الفعالة)، "
        "dosage_form (الشكل الصيدلاني مثل أقراص/شراب/حقن)، strength (التركيز مثل 500 مجم)، "
        "manufacturer (الشركة المصنعة)، barcode (الباركود إن وجد).\n"
        "إذا لم يوجد عمود مخصص للتركيز أو الشكل الصيدلاني، استنتجهما من نص اسم الصنف نفسه إن أمكن.\n"
        "اترك أي حقل غير متوفر فارغاً \"\". أجب بمصفوفة JSON فقط بنفس عدد وترتيب الصفوف المُدخلة، "
        'بالشكل: [{"name": "...", "generic_name": "...", "dosage_form": "...", "strength": "...", '
        '"manufacturer": "...", "barcode": "..."}, ...] بلا أي نص إضافي.'
    )
    messages = [
        {"role": "system", "content": "أنت نظام استخراج بيانات دوائية دقيق. أجب بمصفوفة JSON صحيحة فقط بلا مقدمة أو شرح."},
        {"role": "user", "content": prompt},
    ]

    max_tokens = min(4000, max(400, len(chunk) * 60))
    raw = _call_deepseek(messages, max_tokens=max_tokens)

    parsed = _parse_json_array(raw)
    if parsed is not None and len(parsed) == len(chunk):
        return [_clean_extracted_row(item) for item in parsed]

    if retry:
        return _extract_drug_chunk(chunk, retry=False)

    logger.warning("extract_drug_rows_batch: failed to parse AI response for chunk of %d rows", len(chunk))
    return [{} for _ in chunk]


def _parse_json_array(raw: str):
    import re
    match = re.search(r'\[.*\]', raw, re.DOTALL)
    if not match:
        return None
    try:
        parsed = json.loads(match.group())
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, list) else None


def _clean_extracted_row(item) -> dict:
    if not isinstance(item, dict):
        return {}
    return {field: str(item.get(field) or '').strip() for field in _DRUG_EXTRACTION_FIELDS}


def match_drug_to_master(candidate: dict, candidate_master_names: list) -> str | None:
    """
    Second-pass AI tiebreaker for ambiguous (fuzzy-band) drug matches only —
    the stdlib difflib pass in apps.catalog.matching is the primary/cheap
    dedup mechanism; this is called just for the handful of genuinely
    ambiguous rows, same cost-control principle as match_category_name's
    per-distinct-string caching in product_importer.py.

    Returns the matched name from candidate_master_names, or None (caller
    should treat the candidate as a new drug).
    """
    if not candidate_master_names:
        return None

    api_key = settings.DEEPSEEK_API_KEY
    if not api_key or current_ai_paused.get():
        return None

    label = candidate.get('generic_name') or candidate.get('name') or ''
    strength = candidate.get('strength', '')
    dosage_form = candidate.get('dosage_form', '')
    names_text = "، ".join(f'"{n}"' for n in candidate_master_names[:30])

    prompt = (
        f'الدواء المستخرج من قائمة الأسعار: "{label}"، التركيز: "{strength}"، الشكل الصيدلاني: "{dosage_form}"\n'
        f'أدوية موجودة بالفعل في الكتالوج الرئيسي (بنفس المادة الفعالة تقريباً): {names_text}\n\n'
        'هل هذا الدواء نفس أحد الأدوية الموجودة (نفس المادة الفعالة والتركيز والشكل الصيدلاني، '
        'مع تجاهل اختلافات إملائية بسيطة)؟\n'
        'إذا نعم: اكتب الاسم الدقيق من القائمة فقط بدون أي نص آخر.\n'
        'إذا لا (دواء مختلف فعلاً): اكتب كلمة "جديد" فقط.'
    )
    messages = [
        {"role": "system", "content": "أنت صيدلي خبير في مطابقة الأدوية. أجب بالاسم الدقيق من القائمة أو بكلمة 'جديد' فقط."},
        {"role": "user", "content": prompt},
    ]

    try:
        result = _call_deepseek(messages, max_tokens=60).strip().strip('"').strip("'")
    except Exception:
        return None

    if not result or result == 'جديد':
        return None
    if result in candidate_master_names:
        return result
    result_lower = result.lower()
    for name in candidate_master_names:
        if name.lower() == result_lower:
            return name
    return None
