"""
Core Models - النماذج الأساسية
Multi-Tenant System
"""
from contextvars import ContextVar

from django.db import models, transaction
from django.conf import settings
from django.utils.text import slugify
from django.utils import timezone

from .constants import DEFAULT_COUNTRY, DEFAULT_TIMEZONE


# Context flag used during Tenant deletion to bypass related system-default protection signals
tenant_deletion_in_progress = ContextVar('tenant_deletion_in_progress', default=False)


# ============================================
# MANAGERS & QUERYSETS
# ============================================

class TenantQuerySet(models.QuerySet):
    """QuerySet مخصص للفلترة التلقائية بناءً على الـ Tenant"""
    
    def for_tenant(self, tenant):
        """فلترة البيانات حسب tenant معين"""
        return self.filter(tenant=tenant)

    def for_branch(self, branch, strict=True):
        """
        فلترة البيانات حسب فرع معين (للنسخة multi_branch فقط).
        branch=None لا يفلتر شيء (المستخدم المركزي/الأدمن أو tenant بدون فروع).
        عند تحديد فرع لا تظهر إلا سجلاته: لا سجلات الفروع الأخرى ولا السجلات
        بلا فرع (كل شغل الفرع مستقل عن غيره). strict=False يُبقي سلوك إظهار
        السجلات بلا فرع لحالات خاصة فقط.
        """
        if branch is None:
            return self
        if strict:
            return self.filter(branch=branch)
        return self.filter(models.Q(branch=branch) | models.Q(branch__isnull=True))


class TenantManager(models.Manager):
    """Manager مخصص للفلترة التلقائية"""

    def get_queryset(self):
        return TenantQuerySet(self.model, using=self._db)

    def for_tenant(self, tenant):
        return self.get_queryset().for_tenant(tenant)

    def for_branch(self, branch, strict=True):
        return self.get_queryset().for_branch(branch, strict=strict)


# فرع الطلب الحالي لمستخدم مربوط بفرع (يضبطه TenantMiddleware). يقرؤه
# BranchScopedManager ليعزل سجلات الفرع تلقائياً في أي استعلام، بدل الاعتماد
# على أن يتذكر كل view استدعاء for_branch(). خارج دورة الطلب (أوامر الإدارة،
# المهام الخلفية، الاختبارات المباشرة) يبقى None فلا فلترة.
current_branch_id = ContextVar('current_branch_id', default=None)

# هل خدمات الذكاء الاصطناعي موقوفة لمشترك الطلب الحالي (يضبطه TenantMiddleware). تقرؤه نقطة الاتصال
# بالمزوّد نفسها (apps/ai/services.py) فيشمل الإيقاف كل استدعاء: المساعد والنصائح والاستيراد والإشعارات.
current_ai_paused = ContextVar('current_ai_paused', default=False)
# رسالة واحدة لكل المستخدمين، بلا ذكر السبب (قرار المالك)
AI_PAUSED_MESSAGE = 'لا يمكنك استخدام الذكاء الاصطناعي في الوقت الحالي. للاستفسار يرجى التواصل مع الدعم الفني.'


class BranchScopedQuerySet(TenantQuerySet):
    def for_branch(self, branch, strict=True):
        # سجلات هذه الموديلات تتبع فرعاً واحداً دائماً: لا يُعاد "بلا فرع" لفرع محدد.
        return super().for_branch(branch, strict=True)


class BranchScopedManager(TenantManager):
    """
    Manager للسجلات التي يملكها فرع واحد حصراً (العملاء، الموردون، المناديب):
    عند وجود فرع للطلب الحالي لا تظهر إلا سجلات ذلك الفرع — لا سجلات الفروع
    الأخرى ولا السجلات بلا فرع. المستخدم المركزي (بلا فرع) يرى الكل كالمعتاد.
    استعمل `Model.unscoped` فقط حين يلزم فعلاً النظر عبر كل الفروع (مثل توليد
    الأكواد المتسلسلة على مستوى المشترك).
    """

    def get_queryset(self):
        qs = BranchScopedQuerySet(self.model, using=self._db)
        branch_id = current_branch_id.get()
        if branch_id is not None:
            qs = qs.filter(branch_id=branch_id)
        return qs


# ============================================
# BUSINESS TYPES
# ============================================

class BusinessType(models.Model):
    """أنواع الأنشطة التجارية المدعومة"""
    
    name = models.CharField('الاسم بالإنجليزية', max_length=100, unique=True)
    name_ar = models.CharField('الاسم بالعربية', max_length=100)
    slug = models.SlugField('الرمز', unique=True)
    icon = models.CharField('الأيقونة', max_length=50, default='fa-store')
    description = models.TextField('الوصف', blank=True)
    features = models.JSONField('المميزات', default=dict, blank=True)
    is_active = models.BooleanField('نشط', default=True)
    display_order = models.IntegerField('ترتيب العرض', default=0)
    
    created_at = models.DateTimeField('تاريخ الإنشاء', auto_now_add=True)
    updated_at = models.DateTimeField('تاريخ التحديث', auto_now=True)
    
    class Meta:
        db_table = 'business_types'
        verbose_name = 'نوع نشاط تجاري'
        verbose_name_plural = 'أنواع الأنشطة التجارية'
        ordering = ['display_order', 'name_ar']
    
    def __str__(self):
        return self.name_ar
    
    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)


# ============================================
# TENANT (المشترك/النشاط التجاري)
# ============================================

class Tenant(models.Model):
    """
    Tenant - المشترك/النشاط التجاري
    كل مشترك له بياناته المنفصلة تماماً
    """
    
    VERSION_TYPES = (
        ('single_store', 'محل واحد بمخزن واحد'),
        ('multi_stock', 'محل واحد بمخازن متعددة'),
        ('multi_branch', 'فروع متعددة (محلات ومخازن)'),
    )
    
    # "تجريبي" ليس باقة — هو حالة الحساب (is_demo)، مستقلة تماماً عن الباقة
    # المطلوبة. المسجّل يختار إحدى الباقات الحقيقية أدناه منذ التسجيل، والمشرف
    # هو من يقرر عند الاعتماد إن كان الحساب تجريبياً أم حقيقياً (is_demo).
    SUBSCRIPTION_PLANS = (
        ('basic', 'أساسي'),
        ('pro', 'احترافي'),
        ('enterprise', 'مؤسسات'),
    )

    # Features available per plan
    PLAN_FEATURES = {
        'basic':      {'ai_assistant': False, 'smart_tips': False, 'store': False, 'agents': False, 'auto_backup': False, 'auto_backup_daily': 0},
        'pro':        {'ai_assistant': True,  'smart_tips': True,  'store': True,  'agents': True,  'auto_backup': True,  'auto_backup_daily': 1},
        'enterprise': {'ai_assistant': True,  'smart_tips': True,  'store': True,  'agents': True,  'auto_backup': True,  'auto_backup_daily': 2},
    }

    # Version-type / stock / branch / user ceilings per plan — must match the
    # numbers promised on the pricing page (apps/core/views.py `pricing`).
    # 'enterprise' branch cap has no marketed number ("فروع متعددة"); 10 is a
    # sensible default, adjustable per-tenant via the admin tenant form like
    # any other limit.
    PLAN_LIMITS = {
        'basic':      {'allowed_version_types': ['single_store'], 'max_stocks': 1,  'max_branches': 0,  'max_users': 5},
        'pro':        {'allowed_version_types': ['single_store', 'multi_stock'], 'max_stocks': 5,  'max_branches': 0,  'max_users': 15},
        'enterprise': {'allowed_version_types': ['single_store', 'multi_stock', 'multi_branch'], 'max_stocks': 20, 'max_branches': 10, 'max_users': 40},
    }

    # Basic Info
    name = models.CharField('اسم النشاط التجاري', max_length=200)
    slug = models.SlugField('الرمز', max_length=200, unique=True)
    business_type = models.ForeignKey(
        BusinessType,
        on_delete=models.PROTECT,
        verbose_name='نوع النشاط',
        related_name='tenants'
    )
    logo = models.ImageField('الشعار', upload_to='tenants/logos/', blank=True, null=True)
    
    # Contact Info
    email = models.EmailField('البريد الإلكتروني', blank=True)
    phone = models.CharField('رقم الهاتف', max_length=20, blank=True)
    address = models.TextField('العنوان', blank=True)
    city = models.CharField('المدينة', max_length=100, blank=True)
    country = models.CharField('البلد', max_length=100, blank=True, default=DEFAULT_COUNTRY)
    
    # Subscription
    subscription_plan = models.CharField(
        'الباقة',
        max_length=20,
        choices=SUBSCRIPTION_PLANS,
        default='basic'
    )
    subscription_start = models.DateField('بداية الاشتراك', default=timezone.now)
    subscription_expires = models.DateField('نهاية الاشتراك', null=True, blank=True)
    is_active = models.BooleanField('نشط', default=True)
    is_demo = models.BooleanField('حساب تجريبي', default=False)
    # إيقاف مؤقت بقرار إدارة المنصة، مستقل عن الباقة: بقية النظام تعمل كالمعتاد.
    ai_paused = models.BooleanField('إيقاف خدمات الذكاء الاصطناعي', default=False)
    is_approved = models.BooleanField('معتمد', default=True)
    approved_at = models.DateTimeField('تاريخ الاعتماد', null=True, blank=True)
    
    # System Settings
    version_type = models.CharField(
        'نوع النسخة',
        max_length=20,
        choices=VERSION_TYPES,
        default='single_store'
    )
    max_branches = models.IntegerField('عدد الفروع', default=1)
    max_stocks = models.IntegerField('عدد المخازن', default=1)
    max_users = models.IntegerField('عدد المستخدمين', default=5)
    
    # Settings
    timezone = models.CharField('المنطقة الزمنية', max_length=50, default=DEFAULT_TIMEZONE)
    language = models.CharField('اللغة', max_length=10, default='ar')
    currency = models.CharField('العملة', max_length=3, default='SDG')

    # Hard Currency Mode
    hard_currency_mode = models.BooleanField('وضع العملة الصعبة', default=False)

    # نمط المشتريات في نسخة المؤسسات: 'decentralized' (الافتراضي) كل فرع يشتري من
    # موردينه ويدير مخازنه. 'hybrid' يضيف مخزناً ومشتريات وموردين مركزيين تديرها
    # الإدارة وتوزّعها على الفروع بشحنات يؤكدها الفرع، ويبقى الشراء المحلي للفرع
    # مسموحاً. لا يُفعَّل خارج multi_branch ولا يُعاد منه بعد وجود بيانات مركزية.
    # 'central' مركزي بالكامل: الإدارة وحدها تشتري وتدير الموردين وحساباتهم، والفرع يرسل
    # طلب شراء ويستلم الشحنات؛ شاشات المشتريات والموردين نفسها (بأسمائها وصلاحياتها
    # المعتادة) تعمل في لوحة مدير النشاط ولا تظهر في لوحة الفرع.
    # 'decentralized' قيمة قديمة تعني «لم يُحدَّد النمط بعد» لمشتركي ما قبل الميزة، ولا تُعرض خياراً جديداً.
    PURCHASING_MODE_CHOICES = (
        ('decentralized', 'لامركزي (كل فرع يشتري لنفسه)'),
        ('hybrid', 'هجين (شراء مركزي من الإدارة + شراء الفروع)'),
        ('central', 'مركزي (الإدارة تشتري والفروع ترسل طلبات الشراء)'),
    )
    purchasing_mode = models.CharField(
        'نمط المشتريات', max_length=15, choices=PURCHASING_MODE_CHOICES, default='decentralized'
    )
    # يُحدَّد النمط مرة واحدة عند إنشاء المشترك (التسجيل أو إضافته من لوحة المنصة) ثم يُقفل:
    # لا يغيّره أحد بعد ذلك. مشتركو ما قبل هذه الميزة غير مقفولين، فتحدد لهم إدارة المنصة النمط مرة واحدة.
    purchasing_mode_locked = models.BooleanField('نمط المشتريات مقفول', default=False)
    hard_currency = models.CharField('العملة الصعبة', max_length=3, default='USD', blank=True)
    exchange_rate = models.DecimalField(
        'سعر الصرف',
        max_digits=12, decimal_places=2, default=1,
        help_text='سعر العملة المحلية مقابل وحدة واحدة من العملة الصعبة'
    )
    exchange_rate_updated_at = models.DateTimeField('آخر تحديث للسعر', null=True, blank=True)
    
    # Terms of Service
    terms_accepted_at = models.DateTimeField('تاريخ قبول الاتفاقية', null=True, blank=True)
    terms_version     = models.CharField('إصدار الاتفاقية المقبولة', max_length=20, blank=True)

    # Meta
    created_at = models.DateTimeField('تاريخ الإنشاء', auto_now_add=True)
    updated_at = models.DateTimeField('تاريخ التحديث', auto_now=True)
    
    class Meta:
        db_table = 'tenants'
        verbose_name = 'مشترك'
        verbose_name_plural = 'المشتركين'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['slug']),
            models.Index(fields=['is_active']),
        ]
    
    def __str__(self):
        return self.name
    
    def save(self, *args, **kwargs):
        if not self.slug:
            import uuid
            base_slug = slugify(self.name, allow_unicode=True) or str(uuid.uuid4())[:8]
            slug = base_slug
            counter = 1
            while Tenant.objects.filter(slug=slug).exists():
                slug = f"{base_slug}-{counter}"
                counter += 1
            self.slug = slug
        # نمط المشتريات المقفول لا يتغير أبداً (لا من الواجهة ولا من الكود).
        if self.pk:
            previous = Tenant.objects.filter(pk=self.pk).values('purchasing_mode', 'purchasing_mode_locked').first()
            if previous and previous['purchasing_mode_locked']:
                if self.purchasing_mode != previous['purchasing_mode']:
                    raise ValueError('نمط المشتريات يُحدَّد مرة واحدة عند إنشاء المشترك ولا يمكن تغييره.')
                self.purchasing_mode_locked = True
            elif previous and self.purchasing_mode == 'central' and previous['purchasing_mode'] != 'central':
                blocker = self.central_mode_blocker()
                if blocker:
                    raise ValueError(blocker)
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        token = tenant_deletion_in_progress.set(True)
        try:
            return super().delete(*args, **kwargs)
        finally:
            tenant_deletion_in_progress.reset(token)
    
    def is_subscription_valid(self):
        """هل الاشتراك ساري"""
        if not self.is_active:
            return False
        if not self.subscription_expires:
            return True
        return self.subscription_expires >= timezone.localdate()

    def days_until_expiry(self):
        """عدد الأيام المتبقية على انتهاء الاشتراك"""
        if not self.subscription_expires:
            return None
        delta = self.subscription_expires - timezone.localdate()
        return delta.days

    def plan_allows(self, feature: str) -> bool:
        """هل الباقة الحالية تتيح ميزة معينة"""
        return bool(self.PLAN_FEATURES.get(self.subscription_plan, {}).get(feature, False))

    @property
    def plan_limits(self) -> dict:
        """حدود نوع النسخة/المخازن/الفروع/المستخدمين المسموح بها لباقة هذا المشترك"""
        return self.PLAN_LIMITS.get(self.subscription_plan, self.PLAN_LIMITS['basic'])

    def plan_allows_version_type(self, version_type: str) -> bool:
        return version_type in self.plan_limits['allowed_version_types']

    def is_enterprise(self) -> bool:
        """
        Gate واحد مركزي لكل منطق Enterprise الجديد (خطة التنفيذ، القسم 1).
        True فقط لو النسخة multi_branch. أي كود جديد خاص بـ Enterprise يجب أن
        يُغلَّف بهذا الشرط لضمان عدم تأثر single_store/multi_stock إطلاقاً.
        """
        return self.version_type == 'multi_branch'

    def branches_manage_items(self) -> bool:
        """نسخة المؤسسات + مدير النشاط سمح للفروع بإضافة منتجاتها للكتالوج المركزي."""
        if not self.is_enterprise():
            return False
        return Settings.objects.filter(tenant=self, branches_can_manage_items=True).exists()

    def is_hybrid_purchasing(self) -> bool:
        """الشراء المركزي مفعّل: نسخة المؤسسات + نمط المشتريات "هجين"."""
        return self.is_enterprise() and self.purchasing_mode == 'hybrid'

    @property
    def hybrid_purchasing(self) -> bool:
        """خاصية للاستعلام من شجرة الصلاحيات (requires_flag)."""
        return self.is_hybrid_purchasing()

    def central_mode_blocker(self):
        """
        سبب يمنع تحويل مشترك قائم إلى النمط «مركزي» (نص عربي) أو None إن جاز.
        في المركزي لا يوجد شراء ولا موردون عند الفروع، فبقاء بيانات شراء فرعية يجعلها
        مخفية عن الجميع؛ لذلك يُمنع التحويل ما دامت موجودة (يُحدَّد النمط للمشترك الجديد عند الإنشاء).
        """
        if not self.pk:
            return None
        from apps.purchases.models import PurchaseInvoice
        from apps.suppliers.models import Supplier
        if PurchaseInvoice.objects.filter(tenant=self).exclude(stock__is_central=True).exists():
            return 'لا يمكن التحويل إلى النمط المركزي: توجد فواتير شراء مسجّلة على مخازن الفروع.'
        if Supplier.unscoped.filter(tenant=self, branch__isnull=False).exists():
            return 'لا يمكن التحويل إلى النمط المركزي: توجد موردون مسجّلون لدى الفروع.'
        return None

    def is_central_purchasing(self) -> bool:
        """المشتريات مركزية بالكامل: نسخة المؤسسات + نمط المشتريات "مركزي"."""
        return self.is_enterprise() and self.purchasing_mode == 'central'

    def has_central_warehouse(self) -> bool:
        """يوجد مخزن مركزي وشحنات توزيع على الفروع (النمطان "هجين" و"مركزي")."""
        return self.is_hybrid_purchasing() or self.is_central_purchasing()

    @property
    def central_purchasing(self) -> bool:
        """خاصية للاستعلام من شجرة الصلاحيات (requires_flag)."""
        return self.is_central_purchasing()

    @property
    def central_warehouse(self) -> bool:
        """خاصية للاستعلام من شجرة الصلاحيات (requires_flag)."""
        return self.has_central_warehouse()

    def auto_backup_daily_count(self) -> int:
        """عدد النسخ الاحتياطية التلقائية يومياً حسب الباقة"""
        return self.PLAN_FEATURES.get(self.subscription_plan, {}).get('auto_backup_daily', 0)


# ============================================
# TENANT CAPABILITIES (قدرات النشاط التجاري)
# ============================================

class TenantCapabilities(models.Model):
    """
    القدرات التشغيلية لكل tenant.
    تُملأ تلقائياً من BusinessType عند الإنشاء، وقابلة للتعديل لاحقاً.
    """

    tenant = models.OneToOneField(
        Tenant,
        on_delete=models.CASCADE,
        verbose_name='المشترك',
        related_name='capabilities'
    )

    # تتبع المنتجات
    has_expiry_dates = models.BooleanField('تواريخ انتهاء الصلاحية', default=False)
    has_batch_numbers = models.BooleanField('أرقام الدُفعات', default=False)
    has_serial_numbers = models.BooleanField('أرقام تسلسلية', default=False)

    # الكميات
    has_weight_items = models.BooleanField('منتجات بالوزن أو الحجم', default=False)

    # العمليات
    has_services = models.BooleanField('بنود الخدمة', default=False)
    has_manufacturing = models.BooleanField('التصنيع والوصفات من مواد خام', default=False)
    has_work_orders = models.BooleanField('أوامر العمل', default=False)

    # نموذج البيع (تجزئة مقابل توزيع بالجملة)
    has_pos = models.BooleanField('نقطة البيع (POS)', default=True)
    has_sales_invoice = models.BooleanField('إنشاء فاتورة مبيعات يدوياً', default=False)
    has_agents_module = models.BooleanField('المناديب ومندوبو المبيعات', default=False)

    # خصائص الصيدليات
    has_drug_classification = models.BooleanField('تصنيف الأدوية (مادة فعالة، شركة مصنعة، وصفة، مخدرات)', default=False)
    has_item_alternatives = models.BooleanField('بدائل الأصناف', default=False)
    has_expiry_alerts = models.BooleanField('تنبيهات انتهاء الصلاحية', default=False)
    has_branch_stock_lookup = models.BooleanField('الاستعلام عن توفر الصنف بمخازن أخرى', default=False)
    has_insurance_billing = models.BooleanField('الفوترة عبر شركات التأمين', default=False)

    created_at = models.DateTimeField('تاريخ الإنشاء', auto_now_add=True)
    updated_at = models.DateTimeField('تاريخ التحديث', auto_now=True)

    class Meta:
        db_table = 'tenant_capabilities'
        verbose_name = 'قدرات النشاط'
        verbose_name_plural = 'قدرات الأنشطة'

    def __str__(self):
        return f"قدرات {self.tenant.name}"

    @classmethod
    def from_business_type(cls, tenant):
        """إنشاء قدرات tenant من features نوع النشاط التجاري"""
        features = tenant.business_type.features if tenant.business_type else {}
        return cls(
            tenant=tenant,
            has_expiry_dates=features.get('has_expiry_dates', False),
            has_batch_numbers=features.get('has_batch_numbers', False),
            has_serial_numbers=features.get('has_serial_numbers', False),
            has_weight_items=features.get('has_weight_items', False),
            has_services=features.get('has_services', False),
            has_manufacturing=features.get('has_manufacturing', False),
            has_work_orders=features.get('has_work_orders', False),
            has_pos=features.get('has_pos', True),
            has_sales_invoice=features.get('has_sales_invoice', False),
            has_agents_module=features.get('has_agents_module', False),
            has_drug_classification=features.get('has_drug_classification', False),
            has_item_alternatives=features.get('has_item_alternatives', False),
            has_expiry_alerts=features.get('has_expiry_alerts', False),
            has_branch_stock_lookup=features.get('has_branch_stock_lookup', False),
            has_insurance_billing=features.get('has_insurance_billing', False),
        )


# ============================================
# BRANCH (فروع النشاط التجاري)
# ============================================

class Branch(models.Model):
    """
    فرع فيزيائي للنشاط التجاري (للنسخة multi_branch).
    كل Stock يمكن أن يرتبط بفرع واحد — راجع Stock.branch في apps/stocks/models.py.
    """

    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.CASCADE,
        verbose_name='المشترك',
        related_name='branches'
    )
    name = models.CharField('اسم الفرع', max_length=200)
    code = models.CharField('الرمز', max_length=20, blank=True)
    address = models.TextField('العنوان', blank=True)
    phone = models.CharField('الهاتف', max_length=20, blank=True)
    is_active = models.BooleanField('نشط', default=True)
    is_default = models.BooleanField('الفرع الافتراضي', default=False)
    manager = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        verbose_name='مدير الفرع',
        related_name='managed_branches',
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField('تاريخ الإنشاء', auto_now_add=True)
    updated_at = models.DateTimeField('تاريخ التحديث', auto_now=True)

    class Meta:
        db_table = 'branches'
        verbose_name = 'فرع'
        verbose_name_plural = 'الفروع'
        ordering = ['-is_default', 'name']
        unique_together = [('tenant', 'code')]
        indexes = [
            models.Index(fields=['tenant', 'is_active']),
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.code:
            last = (
                Branch.objects.filter(tenant=self.tenant)
                .exclude(code='')
                .order_by('-id')
                .first()
            )
            next_num = 1
            if last and last.code.startswith('BR-'):
                try:
                    next_num = int(last.code.split('-')[-1]) + 1
                except ValueError:
                    next_num = Branch.objects.filter(tenant=self.tenant).count() + 1
            self.code = f"BR-{next_num:03d}"

        if not self.pk and not Branch.objects.filter(tenant=self.tenant).exists():
            self.is_default = True

        super().save(*args, **kwargs)

    @staticmethod
    @transaction.atomic
    def assign_manager(branch, user):
        """
        يعيّن مستخدماً مديراً لفرع (خطة تنفيذ Enterprise، القسم 7.1)، ويزامن
        ذلك مع الآلية الفعلية للأدوار في الكود الحالي: "مدير الفرع" في هذا
        النظام هو User.is_branch_supervisor=True مربوط بـ User.branch — لا
        يوجد حقل branch_role منفصل. Branch.manager (هذا الحقل) هو مرآة
        مساعدة فقط للعرض/الإدارة السريعة (القسم 2.3)، وهذه الدالة هي نقطة
        الدخول الوحيدة التي يجب أن تُحدِّث الاثنين معاً حتى لا يختلفا.

        - user=None: يزيل مدير الفرع الحالي (يُخفَّض إلى موظف عادي) بلا تعيين بديل.
        - المدير السابق لنفس الفرع (إن وُجد ومختلف عن user الجديد) يُخفَّض
          تلقائياً إلى is_branch_supervisor=False — قاعدة "مدير واحد نشط لكل
          فرع"، مُنفَّذة هنا على مستوى الخدمة لا كقيد DB صارم.
        """
        old_manager = branch.manager
        if old_manager and old_manager != user:
            old_manager.is_branch_supervisor = False
            old_manager.save(update_fields=['is_branch_supervisor'])

        branch.manager = user
        branch.save(update_fields=['manager', 'updated_at'])

        if user is not None:
            user.branch = branch
            user.is_branch_supervisor = True
            user.save(update_fields=['branch', 'is_branch_supervisor'])

    @staticmethod
    def can_add_branch(tenant):
        """هل يستطيع هذا الـ tenant إضافة فرع جديد؟"""
        if tenant.version_type != 'multi_branch':
            return False
        current_count = Branch.objects.filter(tenant=tenant, is_active=True).count()
        return current_count < tenant.max_branches


# ============================================
# SETTINGS
# ============================================

class Settings(models.Model):
    """إعدادات خاصة بكل Tenant"""
    
    tenant = models.OneToOneField(
        Tenant,
        on_delete=models.CASCADE,
        verbose_name='المشترك',
        related_name='settings'
    )
    
    # Invoice Settings
    invoice_prefix = models.CharField('بادئة الفاتورة', max_length=10, default='INV')
    invoice_footer = models.TextField('تذييل الفاتورة', blank=True)
    invoice_color = models.CharField('لون الفاتورة', max_length=7, default='#c9840f')
    print_sale_invoice = models.BooleanField('طباعة فاتورة البيع', default=True)
    print_purchase_invoice = models.BooleanField('طباعة فاتورة الشراء', default=True)
    print_agent_name = models.BooleanField('طباعة اسم المندوب في الفاتورة', default=False)
    
    # Tax Settings
    tax_enabled = models.BooleanField('تفعيل الضرائب', default=False)
    tax_value = models.DecimalField('قيمة الضريبة %', max_digits=5, decimal_places=2, default=0)
    tax_number = models.CharField('الرقم الضريبي', max_length=50, blank=True)
    
    # Stock Settings
    show_zero_stock = models.BooleanField('إظهار منتجات بمخزون صفر', default=True)
    low_stock_alert = models.BooleanField('تنبيه المخزون المنخفض', default=True)

    # نسخة المؤسسات: يسمح مدير النشاط للفروع بإضافة منتجات للكتالوج المركزي
    # (يتحكم كل فرع في منتجاته التي أضافها فقط)
    branches_can_manage_items = models.BooleanField('السماح للفروع بإضافة منتجات', default=False)
    
    # Display Settings
    items_per_page = models.IntegerField('عدد العناصر في الصفحة', default=25)
    date_format = models.CharField('تنسيق التاريخ', max_length=20, default='%Y-%m-%d')
    
    # Security
    delete_password = models.CharField('كلمة مرور الحذف', max_length=100, default='delete123')
    
    # Notifications
    email_notifications = models.BooleanField('إشعارات البريد', default=True)
    sms_notifications = models.BooleanField('إشعارات SMS', default=False)
    
    # Custom Settings
    custom_settings = models.JSONField('إعدادات مخصصة', default=dict, blank=True)
    
    created_at = models.DateTimeField('تاريخ الإنشاء', auto_now_add=True)
    updated_at = models.DateTimeField('تاريخ التحديث', auto_now=True)
    
    class Meta:
        db_table = 'tenant_settings'
        verbose_name = 'إعدادات'
        verbose_name_plural = 'إعدادات المشتركين'
    
    def __str__(self):
        return f"إعدادات {self.tenant.name}"


# ============================================
# PLATFORM SETTINGS (إعدادات المنصة - Singleton)
# ============================================

class PlatformSettings(models.Model):
    """إعدادات المنصة العامة — Singleton (سجل واحد فقط بـ pk=1)"""

    ANNOUNCEMENT_TYPES = [
        ('info',    'معلوماتي'),
        ('warning', 'تحذير'),
        ('success', 'نجاح'),
        ('danger',  'خطر'),
    ]

    # ── هوية المنصة ─────────────────────────────
    platform_name    = models.CharField('اسم المنصة', max_length=100, default='ENJAZ')
    platform_tagline = models.CharField('الشعار النصي', max_length=200, blank=True)
    platform_logo    = models.ImageField('الشعار', upload_to='platform/', blank=True, null=True)
    platform_favicon = models.ImageField('الأيقونة', upload_to='platform/', blank=True, null=True)
    primary_color    = models.CharField('اللون الأساسي', max_length=7, default='#c9840f')
    footer_text      = models.CharField('نص الفوتر', max_length=300, blank=True)

    # ── وضع الصيانة ─────────────────────────────
    maintenance_mode    = models.BooleanField('وضع الصيانة', default=False)
    maintenance_message = models.TextField('رسالة الصيانة', blank=True,
                                           default='النظام قيد الصيانة حالياً. سنعود قريباً.')

    # ── التسجيل الذاتي ──────────────────────────
    self_registration_enabled = models.BooleanField('تفعيل التسجيل الذاتي', default=True)

    # ── الإشعار العام ───────────────────────────
    announcement_active = models.BooleanField('تفعيل الإشعار', default=False)
    announcement_text   = models.CharField('نص الإشعار', max_length=500, blank=True)
    announcement_type   = models.CharField('نوع الإشعار', max_length=10,
                                           choices=ANNOUNCEMENT_TYPES, default='info')

    # ── الإعدادات الافتراضية للمشتركين الجدد ───
    default_currency       = models.CharField('العملة الافتراضية', max_length=3, default='SDG')
    default_timezone       = models.CharField('المنطقة الزمنية الافتراضية', max_length=50,
                                              default='Africa/Khartoum')
    default_tax_enabled    = models.BooleanField('تفعيل الضريبة افتراضياً', default=False)
    default_tax_value      = models.DecimalField('نسبة الضريبة الافتراضية %',
                                                 max_digits=5, decimal_places=2, default=0)
    default_invoice_prefix = models.CharField('بادئة الفاتورة الافتراضية', max_length=10, default='INV')
    default_trial_days     = models.IntegerField('أيام التجربة المجانية', default=14)

    updated_at = models.DateTimeField('آخر تحديث', auto_now=True)

    class Meta:
        db_table = 'platform_settings'
        verbose_name = 'إعدادات المنصة'
        verbose_name_plural = 'إعدادات المنصة'

    def __str__(self):
        return 'إعدادات المنصة'

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


# ============================================
# TENANT MIXIN (للـ Models المشتركة)
# ============================================

class TenantMixin(models.Model):
    """
    Base Model للـ models المشتركة
    كل model يرث من هذا سيكون مرتبط بـ tenant
    """
    
    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.CASCADE,
        verbose_name='المشترك',
        db_index=True
    )
    
    created_at = models.DateTimeField('تاريخ الإنشاء', auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField('تاريخ التحديث', auto_now=True)
    
    # Track who created/updated
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='%(class)s_created',
        verbose_name='أنشئ بواسطة'
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='%(class)s_updated',
        verbose_name='عُدل بواسطة'
    )
    
    objects = TenantManager()
    
    class Meta:
        abstract = True


# ============================================
# ACTIVITY LOG
# ============================================

class ActivityLog(models.Model):
    """
    سجل النشاطات - لتتبع كل العمليات
    """
    
    ACTION_TYPES = (
        ('create', 'إضافة'),
        ('update', 'تعديل'),
        ('delete', 'حذف'),
        ('login', 'تسجيل دخول'),
        ('logout', 'تسجيل خروج'),
        ('view', 'عرض'),
        ('export', 'تصدير'),
        ('import', 'استيراد'),
    )
    
    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.CASCADE,
        verbose_name='المشترك',
        related_name='activity_logs'
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        verbose_name='المستخدم',
        related_name='activity_logs'
    )
    
    action = models.CharField('الإجراء', max_length=20, choices=ACTION_TYPES)
    model_name = models.CharField('النموذج', max_length=100, blank=True)
    object_id = models.IntegerField('معرف العنصر', null=True, blank=True)
    description = models.TextField('الوصف')
    
    ip_address = models.GenericIPAddressField('عنوان IP', null=True, blank=True)
    user_agent = models.TextField('User Agent', blank=True)
    
    metadata = models.JSONField('بيانات إضافية', default=dict, blank=True)
    
    created_at = models.DateTimeField('التاريخ', auto_now_add=True, db_index=True)
    
    class Meta:
        db_table = 'activity_logs'
        verbose_name = 'سجل نشاط'
        verbose_name_plural = 'سجلات النشاطات'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['tenant', '-created_at']),
            models.Index(fields=['user', '-created_at']),
        ]
    
    def __str__(self):
        return f"{self.user} - {self.get_action_display()} - {self.created_at}"


# ============================================
# SUPPORT TICKETS (تذاكر الدعم الفني)
# ============================================

class SupportTicket(models.Model):
    """تذكرة دعم فني - من المشترك إلى مشرف النظام"""

    STATUS_CHOICES = (
        ('open', 'مفتوحة'),
        ('in_progress', 'قيد المعالجة'),
        ('resolved', 'محلولة'),
        ('closed', 'مغلقة'),
    )

    PRIORITY_CHOICES = (
        ('low', 'منخفضة'),
        ('medium', 'متوسطة'),
        ('high', 'عالية'),
        ('urgent', 'عاجلة'),
    )

    CATEGORY_CHOICES = (
        ('technical', 'مشكلة تقنية'),
        ('billing', 'الفاتورة والاشتراك'),
        ('feature', 'طلب ميزة'),
        ('account', 'الحساب والمستخدمين'),
        ('other', 'أخرى'),
    )

    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.CASCADE,
        verbose_name='المشترك',
        related_name='support_tickets'
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        verbose_name='أنشئ بواسطة',
        related_name='created_tickets'
    )
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name='مسند إلى',
        related_name='assigned_tickets'
    )

    subject = models.CharField('الموضوع', max_length=300)
    description = models.TextField('الوصف')
    category = models.CharField('التصنيف', max_length=20, choices=CATEGORY_CHOICES, default='other')
    priority = models.CharField('الأولوية', max_length=10, choices=PRIORITY_CHOICES, default='medium')
    status = models.CharField('الحالة', max_length=15, choices=STATUS_CHOICES, default='open')

    last_reply_at = models.DateTimeField('آخر رد', null=True, blank=True)
    closed_at = models.DateTimeField('تاريخ الإغلاق', null=True, blank=True)

    created_at = models.DateTimeField('تاريخ الإنشاء', auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField('تاريخ التحديث', auto_now=True)

    class Meta:
        db_table = 'support_tickets'
        verbose_name = 'تذكرة دعم'
        verbose_name_plural = 'تذاكر الدعم'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['tenant', '-created_at']),
            models.Index(fields=['status', '-created_at']),
        ]

    def __str__(self):
        return f"#{self.pk} – {self.subject}"

    def is_open(self):
        return self.status in ('open', 'in_progress')


class SupportMessage(models.Model):
    """رسالة ضمن تذكرة دعم"""

    SENDER_TYPE_CHOICES = (
        ('tenant', 'المشترك'),
        ('admin', 'المشرف'),
    )

    ticket = models.ForeignKey(
        SupportTicket,
        on_delete=models.CASCADE,
        verbose_name='التذكرة',
        related_name='messages'
    )
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        verbose_name='المرسل'
    )
    sender_type = models.CharField('نوع المرسل', max_length=10, choices=SENDER_TYPE_CHOICES)
    body = models.TextField('الرسالة')

    created_at = models.DateTimeField('التاريخ', auto_now_add=True, db_index=True)

    class Meta:
        db_table = 'support_messages'
        verbose_name = 'رسالة دعم'
        verbose_name_plural = 'رسائل الدعم'
        ordering = ['created_at']

    def __str__(self):
        return f"رسالة في #{self.ticket_id} من {self.sender}"


# ============================================
# TENANT BACKUPS (النسخ الاحتياطية)
# ============================================

class TenantBackup(models.Model):
    """نسخة احتياطية لبيانات مشترك معين"""

    BACKUP_TYPES = (
        ('manual', 'يدوي'),
        ('auto', 'تلقائي'),
        ('pre_restore', 'نسخة أمان'),
    )

    STATUS_CHOICES = (
        ('completed', 'مكتمل'),
        ('failed', 'فشل'),
        ('in_progress', 'جاري'),
    )

    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.CASCADE,
        related_name='backups',
        verbose_name='المشترك',
    )
    filename = models.CharField('اسم الملف', max_length=255)
    file_path = models.CharField('مسار الملف', max_length=500)
    file_size = models.BigIntegerField('الحجم بالبايت', default=0)
    backup_type = models.CharField('نوع النسخة', max_length=20, choices=BACKUP_TYPES, default='manual')
    status = models.CharField('الحالة', max_length=20, choices=STATUS_CHOICES, default='in_progress')
    notes = models.TextField('ملاحظات', blank=True)
    created_at = models.DateTimeField('تاريخ الإنشاء', auto_now_add=True)

    class Meta:
        db_table = 'tenant_backups'
        verbose_name = 'نسخة احتياطية'
        verbose_name_plural = 'النسخ الاحتياطية'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.tenant.name} — {self.filename}"

    @property
    def file_size_display(self):
        if self.status != 'completed':
            return '—'
        size = self.file_size
        if size < 1024:
            return f"{size} B"
        elif size < 1024 * 1024:
            return f"{size / 1024:.1f} KB"
        return f"{size / (1024 * 1024):.2f} MB"

    @property
    def file_exists(self):
        from pathlib import Path
        return Path(self.file_path).exists()


# ============================================
# ADMIN NOTIFICATIONS (إشعارات مدير النظام)
# ============================================

class AdminNotification(models.Model):
    """إشعارات خاصة بمدير النظام (السوبر يوزر) — مستقلة عن إشعارات المشتركين."""

    TYPE_CHOICES = [
        ('new_tenant',            'مشترك جديد'),
        ('new_ticket',            'تذكرة دعم جديدة'),
        ('subscription_expiring', 'اشتراك قارب الانتهاء'),
        ('subscription_expired',  'اشتراك منتهٍ'),
        ('old_ticket',            'تذكرة مفتوحة منذ فترة'),
        ('exchange_rate',         'اقتراح سعر الصرف'),
        ('general',               'عام'),
    ]
    PRIORITY_CHOICES = [('low', 'منخفضة'), ('medium', 'متوسطة'), ('high', 'عالية')]

    notification_type = models.CharField('النوع', max_length=30, choices=TYPE_CHOICES, default='general')
    priority          = models.CharField('الأولوية', max_length=10, choices=PRIORITY_CHOICES, default='medium')
    title             = models.CharField('العنوان', max_length=200)
    message           = models.TextField('الرسالة')
    is_read           = models.BooleanField('مقروء', default=False)
    link              = models.CharField('الرابط', max_length=300, blank=True)
    ref_key           = models.CharField('مفتاح التكرار', max_length=120, unique=True, blank=True)
    created_at        = models.DateTimeField('تاريخ الإنشاء', auto_now_add=True, db_index=True)

    class Meta:
        db_table = 'admin_notifications'
        verbose_name = 'إشعار إداري'
        verbose_name_plural = 'الإشعارات الإدارية'
        ordering = ['-created_at']

    def __str__(self):
        return self.title

    @classmethod
    def push(cls, *, notification_type, title, message, link='', priority='medium', ref_key=''):
        """Create a notification only if the ref_key hasn't been used before."""
        if ref_key and cls.objects.filter(ref_key=ref_key).exists():
            return None
        return cls.objects.create(
            notification_type=notification_type,
            title=title,
            message=message,
            link=link,
            priority=priority,
            ref_key=ref_key,
        )


class SocialMediaPost(models.Model):
    """منشور تسويقي جاهز للنشر على وسائل التواصل — محتوى خاص بالمنصة نفسها، وليس ببيانات مشترك."""

    CATEGORY_CHOICES = [
        ('comprehensive',  'منشور شامل'),
        ('problem',        'مشكلة'),
        ('feature',        'ميزة'),
        ('business_type',  'حسب نمط الصيدلية'),
        ('trust',          'ثقة وأمان'),
        ('objection',      'معالجة اعتراض'),
        ('tip',            'نصيحة تجارية'),
        ('comparison',     'مقارنة'),
        ('cta',            'دعوة مباشرة'),
        ('engagement',     'تفاعلي'),
        ('sudan_context',  'السياق السوداني'),
    ]

    PUBLISH_CHANNEL_CHOICES = [
        ('facebook',  'فيسبوك'),
        ('instagram', 'إنستقرام'),
        ('whatsapp',  'واتساب'),
        ('tiktok',    'تيك توك'),
        ('other',     'أخرى'),
    ]

    category        = models.CharField('التصنيف', max_length=20, choices=CATEGORY_CHOICES, default='feature', db_index=True)
    content         = models.TextField('المحتوى')
    is_ai_generated = models.BooleanField('مولّد بالذكاء الاصطناعي', default=False)
    is_published    = models.BooleanField('تم النشر', default=False, db_index=True)
    published_at    = models.DateField('تاريخ النشر', null=True, blank=True)
    published_channel = models.CharField('قناة النشر', max_length=20, choices=PUBLISH_CHANNEL_CHOICES, blank=True)
    created_at      = models.DateTimeField('تاريخ الإنشاء', auto_now_add=True, db_index=True)
    updated_at      = models.DateTimeField('تاريخ التحديث', auto_now=True)
    created_by      = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, verbose_name='أنشأه'
    )

    class Meta:
        db_table = 'social_media_posts'
        verbose_name = 'منشور تسويقي'
        verbose_name_plural = 'المنشورات التسويقية'
        ordering = ['-created_at']

    def __str__(self):
        return self.content[:50]


class ClientSurvey(models.Model):
    """رابط استبيان تعريف لعميل مستهدف — يُنشئه مدير المنصة ويرسله للعميل، وتُحفظ ردوده وملف PDF المعبّأ."""

    FORM_CHOICES = [
        ('distribution', 'شركات التوزيع'),
        ('pharmacy',     'الصيدليات'),
    ]

    token         = models.CharField('الرمز', max_length=40, unique=True, db_index=True)
    form_type     = models.CharField('نوع الاستبيان', max_length=20, choices=FORM_CHOICES)
    client_name   = models.CharField('اسم العميل', max_length=200)
    client_phone  = models.CharField('هاتف العميل', max_length=50, blank=True)
    client_note   = models.CharField('ملاحظة داخلية', max_length=300, blank=True)
    created_at    = models.DateTimeField('تاريخ الإنشاء', auto_now_add=True, db_index=True)
    created_by    = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name='+', verbose_name='أنشأه'
    )
    opened_at     = models.DateTimeField('أول فتح للرابط', null=True, blank=True)
    submitted_at  = models.DateTimeField('تاريخ الرد', null=True, blank=True, db_index=True)
    answers       = models.JSONField('الإجابات', default=dict, blank=True)
    pdf_file      = models.FileField('ملف PDF', upload_to='client_surveys/', blank=True)
    email_sent_at = models.DateTimeField('وقت إرسال الإيميل', null=True, blank=True)
    email_error   = models.CharField('خطأ الإرسال', max_length=500, blank=True)

    class Meta:
        db_table = 'client_surveys'
        verbose_name = 'استبيان عميل'
        verbose_name_plural = 'استبيانات العملاء'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.client_name} — {self.get_form_type_display()}'

    @property
    def is_submitted(self):
        return self.submitted_at is not None


class ExchangeRateHistory(models.Model):
    tenant     = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name='exchange_rate_history', db_index=True)
    rate       = models.DecimalField('سعر الصرف', max_digits=12, decimal_places=2)
    changed_at = models.DateTimeField('وقت التغيير', auto_now_add=True, db_index=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, verbose_name='بواسطة'
    )
    notes = models.CharField('ملاحظة', max_length=200, blank=True)

    class Meta:
        db_table      = 'exchange_rate_history'
        ordering      = ['-changed_at']
        verbose_name  = 'سجل سعر الصرف'
        verbose_name_plural = 'سجل أسعار الصرف'

    def __str__(self):
        return f'{self.tenant} — {self.rate} @ {self.changed_at:%Y-%m-%d}'


class MarketExchangeRate(models.Model):
    """
    سعر السوق المرجعي (الموازي) للعملة الصعبة، تُدخله إدارة المنصة يوميًا.

    rate = كم جنيهًا سودانيًا لكل وحدة من العملة. يُدخَل الدولار يدويًا (source='manual')،
    وبقية العملات (ريال، درهم، يوان، جنيه مصري) تُشتق منه بسعرها العالمي مقابل الدولار
    (source='derived'). يقارن بها الأمر المجدول سعر كل مشترك مفعّل للعملة الصعبة.
    """
    SOURCE_CHOICES = (('manual', 'يدوي'), ('derived', 'مشتق من الدولار'))

    currency   = models.CharField('العملة', max_length=3, db_index=True)
    rate       = models.DecimalField('السعر بالجنيه', max_digits=14, decimal_places=2)
    rate_date  = models.DateField('تاريخ السعر', db_index=True)
    source     = models.CharField('المصدر', max_length=10, choices=SOURCE_CHOICES, default='manual')
    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, verbose_name='أدخله',
    )
    created_at = models.DateTimeField('وقت الإدخال', auto_now_add=True)
    updated_at = models.DateTimeField('آخر تحديث', auto_now=True)

    class Meta:
        db_table = 'market_exchange_rates'
        ordering = ['-rate_date', 'currency']
        verbose_name = 'سعر السوق المرجعي'
        verbose_name_plural = 'أسعار السوق المرجعية'
        constraints = [
            models.UniqueConstraint(fields=['currency', 'rate_date'], name='uniq_market_rate_currency_date'),
        ]

    def __str__(self):
        return f'{self.currency} {self.rate} @ {self.rate_date}'


class MarketRateSuggestion(models.Model):
    """
    سعر دولار مقترح يقرؤه النظام آليًا من خلاصة أخبار كل صباح، لتراجعه إدارة المنصة.
    لا يصل أي مشترك منه شيء: الاعتماد يدوي ومنه فقط يُنبَّه المشتركون (راجع MarketExchangeRate).
    """
    STATUS_CHOICES = (('pending', 'بانتظار المراجعة'), ('accepted', 'اعتُمد'), ('dismissed', 'تم تجاهله'))

    usd_sell     = models.DecimalField('متوسط بيع الدولار', max_digits=14, decimal_places=2)
    usd_buy      = models.DecimalField('متوسط شراء الدولار', max_digits=14, decimal_places=2, null=True, blank=True)
    source_name  = models.CharField('المصدر', max_length=80)
    source_url   = models.CharField('رابط المقال', max_length=500)
    # بصمة الرابط (SHA-1): فريدة لمنع تكرار الاقتراح، بدل عمود طويل فريد قد يرفضه MySQL
    source_key   = models.CharField('بصمة الرابط', max_length=40, unique=True, editable=False)
    headline     = models.CharField('العنوان', max_length=300, blank=True)
    published_at = models.DateTimeField('وقت نشر المقال')
    status       = models.CharField('الحالة', max_length=10, choices=STATUS_CHOICES, default='pending', db_index=True)
    fetched_at   = models.DateTimeField('وقت القراءة', auto_now_add=True)

    class Meta:
        db_table = 'market_rate_suggestions'
        ordering = ['-published_at']
        verbose_name = 'اقتراح سعر السوق'
        verbose_name_plural = 'اقتراحات سعر السوق'

    def __str__(self):
        return f'{self.usd_sell} ({self.source_name}) {self.published_at:%Y-%m-%d}'


class GlobalFxRate(models.Model):
    """
    آخر سعر عالمي معروف لعملة غير مربوطة بالدولار (اليوان، الجنيه المصري): وحدات العملة لكل 1 دولار.
    يُحدَّث في الخلفية (الأمر الصباحي أو زر «افحص الآن») ويستخدمه حفظ سعر السوق دون أي استدعاء
    شبكة، لأن انتظار مصدر خارجي أثناء الطلب كان يؤخر الحفظ نصف دقيقة.
    """
    currency   = models.CharField('العملة', max_length=3, unique=True)
    per_usd    = models.DecimalField('وحدات لكل 1 دولار', max_digits=16, decimal_places=6)
    updated_at = models.DateTimeField('آخر تحديث', auto_now=True)

    class Meta:
        db_table = 'global_fx_rates'
        verbose_name = 'سعر عالمي مقابل الدولار'
        verbose_name_plural = 'الأسعار العالمية مقابل الدولار'

    def __str__(self):
        return f'{self.currency} {self.per_usd}/USD'


# ============================================
# SUBSCRIPTION PAYMENTS (مدفوعات الاشتراكات — تسجيل يدوي)
# ============================================

class SubscriptionPayment(models.Model):
    """
    دفعة اشتراك سجّلها مدير المنصة يدوياً لمشترك، وتمدّد اشتراكه عند الحفظ.
    لكل دفعة رقم إيصال متسلسل سنوياً (ENJ-2026-0001) ويُصدَر لها إيصال PDF بترويسة إنجاز.
    الإرسال للمشترك يدوي أيضاً: يضغط المدير «إرسال بالبريد» فيُسجَّل وقته هنا.
    """

    METHOD_CHOICES = [
        ('cash', 'نقداً'),
        ('bank', 'تحويل بنكي'),
        ('wallet', 'محفظة إلكترونية'),
        ('other', 'أخرى'),
    ]
    CURRENCY_CHOICES = [('USD', 'دولار'), ('SDG', 'جنيه (SDG)')]

    tenant = models.ForeignKey(
        'Tenant', on_delete=models.PROTECT, related_name='subscription_payments',
        verbose_name='المشترك',
    )
    receipt_number = models.CharField('رقم الإيصال', max_length=20, unique=True, editable=False)
    amount = models.DecimalField('المبلغ', max_digits=12, decimal_places=2)
    currency = models.CharField('العملة', max_length=3, choices=CURRENCY_CHOICES, default='USD')
    method = models.CharField('طريقة الدفع', max_length=10, choices=METHOD_CHOICES, default='bank')
    reference = models.CharField('المرجع (رقم العملية)', max_length=120, blank=True)
    paid_at = models.DateField('تاريخ الدفع', default=timezone.localdate)

    plan = models.CharField('الباقة', max_length=20, choices=Tenant.SUBSCRIPTION_PLANS)
    period_days = models.PositiveIntegerField('مدة الاشتراك (أيام)')
    period_start = models.DateField('بداية الفترة')
    period_end = models.DateField('نهاية الفترة')
    notes = models.TextField('ملاحظات', blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+', verbose_name='سجّلها',
    )
    created_at = models.DateTimeField('تاريخ التسجيل', auto_now_add=True, db_index=True)
    voided_at = models.DateTimeField('تاريخ الإلغاء', null=True, blank=True)
    emailed_at = models.DateTimeField('آخر إرسال بالبريد', null=True, blank=True)
    emailed_to = models.CharField('أُرسل إلى', max_length=254, blank=True)

    class Meta:
        db_table = 'subscription_payments'
        verbose_name = 'دفعة اشتراك'
        verbose_name_plural = 'مدفوعات الاشتراكات'
        ordering = ['-paid_at', '-id']

    def __str__(self):
        return f'{self.receipt_number} — {self.tenant}'

    @property
    def is_void(self):
        return self.voided_at is not None

    @classmethod
    def next_receipt_number(cls, year):
        prefix = f'ENJ-{year}-'
        last = (cls.objects.select_for_update()
                .filter(receipt_number__startswith=prefix)
                .order_by('-receipt_number').values_list('receipt_number', flat=True).first())
        seq = int(last.rsplit('-', 1)[1]) + 1 if last else 1
        return f'{prefix}{seq:04d}'


# ============================================
# SUBSCRIPTION INVOICES (مطالبات السداد — تُطبع وتُسلَّم للمشترك)
# ============================================

class SubscriptionInvoice(models.Model):
    """
    مطالبة بسداد اشتراك تُطبع بترويسة إنجاز، فيها آخر موعد للسداد يحدده مدير المنصة.
    لا تمدّد الاشتراك ولا تُحتسب إيراداً؛ عند استلام المبلغ تُسجَّل دفعة (SubscriptionPayment)
    وتُربط بالمطالبة فتصير «مسدَّدة».
    """

    tenant = models.ForeignKey(
        'Tenant', on_delete=models.PROTECT, related_name='subscription_invoices', verbose_name='المشترك',
    )
    invoice_number = models.CharField('رقم المطالبة', max_length=20, unique=True, editable=False)
    amount = models.DecimalField('المبلغ', max_digits=12, decimal_places=2)
    currency = models.CharField('العملة', max_length=3, choices=SubscriptionPayment.CURRENCY_CHOICES, default='USD')
    plan = models.CharField('الباقة', max_length=20, choices=Tenant.SUBSCRIPTION_PLANS)
    period_days = models.PositiveIntegerField('مدة الاشتراك (أيام)')
    issue_date = models.DateField('تاريخ الإصدار', default=timezone.localdate)
    due_date = models.DateField('آخر موعد للسداد')
    notes = models.TextField('ملاحظات', blank=True)
    payment = models.OneToOneField(
        SubscriptionPayment, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='invoice', verbose_name='الدفعة المسدِّدة',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+', verbose_name='أصدرها',
    )
    created_at = models.DateTimeField('تاريخ التسجيل', auto_now_add=True, db_index=True)
    voided_at = models.DateTimeField('تاريخ الإلغاء', null=True, blank=True)

    class Meta:
        db_table = 'subscription_invoices'
        verbose_name = 'مطالبة سداد'
        verbose_name_plural = 'مطالبات السداد'
        ordering = ['-issue_date', '-id']

    def __str__(self):
        return f'{self.invoice_number} — {self.tenant}'

    @property
    def is_void(self):
        return self.voided_at is not None

    @property
    def is_paid(self):
        return self.payment_id is not None

    @property
    def is_overdue(self):
        return not self.is_void and not self.is_paid and self.due_date < timezone.localdate()

    @property
    def status(self):
        if self.is_void:
            return 'void'
        if self.is_paid:
            return 'paid'
        return 'overdue' if self.is_overdue else 'open'

    @classmethod
    def next_invoice_number(cls, year):
        prefix = f'ENJ-INV-{year}-'
        last = (cls.objects.select_for_update()
                .filter(invoice_number__startswith=prefix)
                .order_by('-invoice_number').values_list('invoice_number', flat=True).first())
        seq = int(last.rsplit('-', 1)[1]) + 1 if last else 1
        return f'{prefix}{seq:04d}'


# ============================================
# PLATFORM BROADCASTS (إشعارات المنصة المرسلة للمشتركين)
# ============================================

class PlatformBroadcast(models.Model):
    """سجل إشعار أرسله مدير المنصة لمشتركين (يظهر لكل مستخدمي المشترك في جرس الإشعارات)."""

    AUDIENCE_CHOICES = [
        ('all', 'كل المشتركين النشطين'),
        ('plan', 'مشتركو باقة محددة'),
        ('expiring', 'اشتراكهم ينتهي خلال 7 أيام'),
        ('selected', 'مشتركون محددون'),
    ]

    title = models.CharField('العنوان', max_length=200)
    message = models.TextField('الرسالة')
    link = models.CharField('الرابط', max_length=300, blank=True)
    priority = models.CharField('الأولوية', max_length=10, choices=[
        ('low', 'منخفضة'), ('medium', 'متوسطة'), ('high', 'عالية')], default='medium')
    audience = models.CharField('الفئة المستهدفة', max_length=10, choices=AUDIENCE_CHOICES, default='all')
    audience_plan = models.CharField('الباقة', max_length=20, blank=True)
    recipients_count = models.PositiveIntegerField('عدد المشتركين', default=0)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+', verbose_name='أرسلها',
    )
    created_at = models.DateTimeField('تاريخ الإرسال', auto_now_add=True, db_index=True)

    class Meta:
        db_table = 'platform_broadcasts'
        verbose_name = 'إشعار منصة'
        verbose_name_plural = 'إشعارات المنصة'
        ordering = ['-created_at']

    def __str__(self):
        return self.title


class RateLimitHit(models.Model):
    """
    سجل محاولات للحد من الإساءة (اختبار خطاب KT-04: لا حد لتخمين كلمة المرور).
    يُحفظ في قاعدة البيانات لا في ذاكرة العملية، فيصمد عبر عمليات gunicorn وإعادة التشغيل.
    المفتاح مثل: login:<ip>:<user> أو reset-ip:<ip>. انظر apps/core/ratelimit.py.
    """
    key = models.CharField('المفتاح', max_length=190, db_index=True)
    created_at = models.DateTimeField('الوقت', default=timezone.now, db_index=True)

    class Meta:
        db_table = 'rate_limit_hits'
        verbose_name = 'محاولة محسوبة'
        verbose_name_plural = 'المحاولات المحسوبة'
        indexes = [models.Index(fields=['key', 'created_at'])]

    def __str__(self):
        return f'{self.key} @ {self.created_at:%Y-%m-%d %H:%M:%S}'
