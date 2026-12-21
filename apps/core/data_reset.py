"""
تصفير بيانات مشترك (للسوبريوزر فقط).

يحذف عمليات المشترك التجريبية ويُبقي بياناته الأساسية (التصنيفات، المنتجات، العملاء، الموردون،
المخازن، الخزائن...) والمستخدمين والصلاحيات والاشتراك. كل بند خيار مستقل يختاره المشرف.

- ينشئ نسخة احتياطية تلقائية قبل التنفيذ (للتراجع من صفحة النسخ الاحتياطي).
- ينفّذ كل شيء داخل transaction واحدة: إما أن ينجح كله أو لا يتغير شيء.
- ترقيم الفواتير والسندات يُولَّد من الموجود، فيعود إلى 1 تلقائياً بعد حذف أصحابه.
- أي موديل جديد له tenant ولم يُصنَّف هنا يُفشل اختبار tests_data_reset (حتى لا تتسرب بيانات قديمة).
"""
from collections import OrderedDict
from decimal import Decimal

from django.apps import apps as django_apps
from django.db import transaction

# ── التصنيف ──────────────────────────────────────────────────────────────────
# kind: delete = حذف الصفوف (الأسطر التابعة تُحذف بالتتالي) | zero = تصفير حقول رقمية
GROUPS = OrderedDict([
    ('sales', {
        'label': 'المبيعات',
        'help': 'فواتير البيع ودفعاتها والمرتجعات وعروض الأسعار وكشوف حسابات العملاء، ومطالبات التأمين المرتبطة بالفواتير وتسوياتها (شركات التأمين والمشتركون يبقون).',
        'kind': 'delete',
        'models': ['insurance.InsuranceClaimSettlement', 'insurance.InsuranceClaim', 'sales.SaleReturn',
                   'sales.SalePayment', 'sales.SaleInvoice', 'sales.SaleQuote', 'sales.CustomerLedger'],
    }),
    ('purchases', {
        'label': 'المشتريات',
        'help': 'فواتير الشراء ودفعاتها والمرتجعات وطلبات التسعير وطلبات الشراء وكشوف حسابات الموردين.',
        'kind': 'delete',
        'models': ['purchases.PurchaseReturn', 'purchases.PurchasePayment', 'purchases.PurchaseInvoice',
                   'purchases.PurchaseRFQ', 'requisitions.PurchaseRequisition', 'purchases.SupplierLedger'],
    }),
    ('stock_ops', {
        'label': 'عمليات المخزون',
        'help': 'حركات المخزون، تحويلات المخازن والفروع، الشحنات، الجرد، الإتلاف، تعديلات الأسعار.',
        'kind': 'delete',
        'models': ['sales.StockMovement', 'stocks.StockTransfer', 'stocks.Shipment', 'stocks.Stocktake',
                   'stocks.StockDestruction', 'branch_transfers.BranchTransfer', 'items.PriceAdjustment',
                   'stocks.ManufacturingOrder'],
    }),
    ('stock_qty', {
        'label': 'كميات المخزون',
        'help': 'تصفير كمية كل منتج في كل مخزن (الكمية والافتتاحية والمحجوزة) وكميات الدفعات (الباتشات). المنتجات نفسها تبقى.',
        'kind': 'zero',
        'targets': [('stocks.StockQuantity', ['quantity', 'opening_quantity', 'reserved_quantity']),
                    ('items.ItemBatch', ['quantity_remaining', 'quantity_received'])],
    }),
    ('treasury_ops', {
        'label': 'حركات الخزائن والبنوك',
        'help': 'حركات الخزائن والحسابات البنكية والتحويلات بينها.',
        'kind': 'delete',
        'models': ['treasury.TreasuryMovement', 'treasury.TreasuryTransfer', 'bank_accounts.BankAccountMovement',
                   'bank_accounts.BankAccountTransfer', 'bank_accounts.TreasuryBankTransfer'],
    }),
    ('treasury_bal', {
        'label': 'أرصدة الخزائن والبنوك',
        'help': 'تصفير رصيد كل خزينة وحساب بنكي. الخزائن والحسابات نفسها تبقى.',
        'kind': 'zero',
        'targets': [('treasury.Treasury', ['current_balance']),
                    ('bank_accounts.BankAccount', ['current_balance'])],
    }),
    ('party_balances', {
        'label': 'الأرصدة الافتتاحية للعملاء والموردين والوكلاء',
        'help': 'تصفير المديونية الافتتاحية. العملاء والموردون والوكلاء أنفسهم يبقون.',
        'kind': 'zero',
        'targets': [('customers.Customer', ['opening_balance']),
                    ('suppliers.Supplier', ['opening_balance']),
                    ('agents.Agent', ['opening_balance'])],
    }),
    ('agents_ops', {
        'label': 'عمليات الوكلاء',
        'help': 'كشوف حسابات الوكلاء وطلبات فواتيرهم.',
        'kind': 'delete',
        'models': ['agents.AgentInvoiceRequest', 'agents.AgentLedger'],
    }),
    ('expenses', {
        'label': 'المصروفات',
        'help': 'سجل المصروفات. تصنيفات المصروفات تبقى.',
        'kind': 'delete',
        'models': ['expenses.Expense'],
    }),
    ('employee_ops', {
        'label': 'معاملات الموظفين',
        'help': 'السلف والرواتب والحوافز. الموظفون أنفسهم يبقون.',
        'kind': 'delete',
        'models': ['employees.EmployeeAdvance', 'employees.EmployeeSalaryPayment',
                   'employees.EmployeeIncentive'],
    }),
    ('online_orders', {
        'label': 'طلبات المتجر الإلكتروني',
        'help': 'الطلبات الواردة من المتجر. إعدادات المتجر تبقى.',
        'kind': 'delete',
        'models': ['store.OnlineOrder'],
    }),
    ('notifications', {
        'label': 'الإشعارات والتعاميم',
        'help': 'إشعارات المشترك وتعاميمه وقراءاتها.',
        'kind': 'delete',
        'models': ['notifications.Notification', 'circulars.CircularRead', 'circulars.Circular'],
    }),
    ('activity', {
        'label': 'سجل النشاط',
        'help': 'سجل التدقيق ونشاط المستخدمين. يُنصح بإبقائه لأنه سجل مراجعة؛ يُضاف إليه سطر بالتصفير دائماً.',
        'kind': 'delete',
        'models': ['core.ActivityLog', 'accounts.UserActivity'],
        'default': False,
    }),
])

# ما يبقى دائماً (للعرض وللاختبار: كل موديل له tenant يجب أن يكون هنا أو في GROUPS)
KEPT_MODELS = {
    'core.TenantCapabilities', 'core.Branch', 'core.Settings', 'core.SupportTicket', 'core.TenantBackup',
    'core.ExchangeRateHistory', 'core.SubscriptionPayment', 'core.SubscriptionInvoice',
    'accounts.User', 'accounts.PermissionGroup',
    'customers.Customer', 'suppliers.Supplier', 'agents.Agent',
    'items.Category', 'items.Unit', 'items.Item', 'items.ItemUnit',
    'treasury.Treasury', 'bank_accounts.BankAccount',
    'expenses.ExpenseCategory', 'stocks.Stock', 'stocks.StockQuantity',
    'store.StoreSettings', 'store.BranchStoreSettings', 'employees.Employee',
    'items.BOMRecipe', 'items.BOMLine', 'items.ItemBatch',
    'insurance.InsuranceCompany', 'insurance.InsuranceMember',
}
# موديلات الأسطر تُحذف بالتتالي مع رأسها فلا تُذكر في GROUPS
CHILD_MODELS = {
    'sales.SaleInvoiceLine', 'sales.SaleReturnLine', 'sales.SaleQuoteLine',
    'purchases.PurchaseInvoiceLine', 'purchases.PurchaseReturnLine', 'purchases.PurchaseRFQLine',
    'requisitions.PurchaseRequisitionLine', 'agents.AgentInvoiceRequestLine',
    'stocks.StockTransferLine', 'stocks.ShipmentLine', 'stocks.StocktakeLine', 'stocks.StockDestructionLine',
    'store.OnlineOrderLine', 'sales.SaleInvoiceLineBatchAllocation', 'sales.SaleReturnLineBatchRestoration',
    'stocks.StockTransferLineBatch', 'stocks.ShipmentLineBatch', 'insurance.InsuranceClaimLine',
}

# تنبيهات عند اختيار بند دون بنود يتسق معها
CONSISTENCY_HINTS = [
    ('sales', 'party_balances', 'حذفت المبيعات دون تصفير أرصدة العملاء الافتتاحية: قد يبقى للعملاء رصيد افتتاحي.'),
    ('sales', 'stock_ops', 'حذفت المبيعات دون عمليات المخزون: تبقى حركات مخزون بلا فواتير.'),
    ('purchases', 'stock_ops', 'حذفت المشتريات دون عمليات المخزون: تبقى حركات مخزون بلا فواتير.'),
    ('sales', 'treasury_ops', 'حذفت المبيعات دون حركات الخزائن: تبقى حركات تحصيل بلا فواتير.'),
    ('purchases', 'treasury_ops', 'حذفت المشتريات دون حركات الخزائن: تبقى حركات دفع بلا فواتير.'),
    ('stock_ops', 'stock_qty', 'حذفت حركات المخزون دون تصفير الكميات: تبقى الكميات الحالية كما هي.'),
    ('treasury_ops', 'treasury_bal', 'حذفت حركات الخزائن دون تصفير الأرصدة: تبقى الأرصدة الحالية كما هي.'),
]


def default_selection():
    return [k for k, g in GROUPS.items() if g.get('default', True)]


def _model(label):
    return django_apps.get_model(label)


def _qs(label, tenant):
    return _model(label)._base_manager.filter(tenant=tenant)


def _count_group(key, tenant):
    g = GROUPS[key]
    if g['kind'] == 'delete':
        n = sum(_qs(m, tenant).count() for m in g['models'])
        for m in g.get('raw_tenant_id', []):
            n += _model(m)._base_manager.filter(tenant_id=tenant.id).count()
        return n
    return sum(_qs(m, tenant).exclude(**{f: Decimal('0') for f in fields[:1]}).count()
               for m, fields in g['targets'])


def preview(tenant):
    """قائمة البنود مع عدد ما سيتأثر في كل منها (للعرض قبل التنفيذ)."""
    out = []
    for key, g in GROUPS.items():
        out.append({
            'key': key, 'label': g['label'], 'help': g['help'], 'kind': g['kind'],
            'default': g.get('default', True), 'count': _count_group(key, tenant),
        })
    return out


def hints_for(selection):
    sel = set(selection)
    return [msg for a, b, msg in CONSISTENCY_HINTS if a in sel and b not in sel]


def reset_tenant_data(tenant, selection, backup=True):
    """
    ينفّذ التصفير للبنود المختارة. يرجع dict: {'backup_id', 'results': {key: عدد}}.
    يرفع ValueError لو الاختيار فارغ أو فيه بند غير معروف.
    """
    selection = [k for k in GROUPS if k in set(selection)]  # بترتيب GROUPS الآمن (الأسطر قبل الرؤوس)
    if not selection:
        raise ValueError('لم يُختر أي بند للتصفير')

    backup_id = None
    if backup:
        from .backup_service import create_backup
        rec = create_backup(tenant, backup_type='pre_restore')
        if rec.status != 'completed':
            raise RuntimeError('فشل إنشاء النسخة الاحتياطية قبل التصفير؛ لم يتغير شيء')
        backup_id = rec.pk

    results = {}
    with transaction.atomic():
        for key in selection:
            g = GROUPS[key]
            n = 0
            if g['kind'] == 'delete':
                for label in g['models']:
                    n += _qs(label, tenant).count()
                    _qs(label, tenant).delete()
                for label in g.get('raw_tenant_id', []):
                    qs = _model(label)._base_manager.filter(tenant_id=tenant.id)
                    n += qs.count()
                    qs.delete()
            else:
                for label, fields in g['targets']:
                    qs = _qs(label, tenant)
                    n += qs.count()
                    qs.update(**{f: Decimal('0') for f in fields})
            results[key] = n
    return {'backup_id': backup_id, 'results': results}
