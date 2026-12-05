"""
Employees — الموظفون
نظام الرواتب والسلف والحوافز والخصومات
"""
from decimal import Decimal
from django.db import models
from django.utils import timezone

from apps.core.models import TenantMixin, TenantManager, BranchScopedManager
from apps.treasury.models import Treasury
from apps.bank_accounts.models import BankAccount



def _lock_and_check_status(instance, *, required=None, forbidden=(), message):
    """
    يقفل صف السجل ويعيد فحص حالته داخل المعاملة نفسها (اختبار خطاب KT-زمن/تزامن):
    كان الفحص يقرأ الحالة بلا قفل، فتمر ستة طلبات متزامنة كلها وتُصرف الأموال ست مرات.
    """
    fresh = type(instance).objects.select_for_update().get(pk=instance.pk)
    if (required is not None and fresh.status not in required) or fresh.status in forbidden:
        raise ValueError(message)
    instance.status = fresh.status


class Employee(TenantMixin):
    # عزل تلقائي بفرع الطلب (BranchScopedManager)؛ unscoped للتعامل عبر كل الفروع
    objects = BranchScopedManager()
    unscoped = TenantManager()

    SALARY_TYPE = [
        ('fixed',  'راتب ثابت'),
        ('hourly', 'بالساعة'),
        ('daily',  'بالأيام'),
    ]

    branch = models.ForeignKey(
        'core.Branch',
        on_delete=models.SET_NULL,
        verbose_name='الفرع',
        related_name='employees',
        null=True,
        blank=True,
    )

    name        = models.CharField('الاسم', max_length=200)
    employee_id = models.CharField('رقم الموظف', max_length=30, blank=True)
    phone       = models.CharField('الهاتف', max_length=20, blank=True)
    position    = models.CharField('المسمى الوظيفي', max_length=200, blank=True)
    department  = models.CharField('القسم', max_length=200, blank=True)
    photo       = models.ImageField('الصورة', upload_to='employees/', blank=True, null=True)

    salary_type = models.CharField('نوع الراتب', max_length=20, choices=SALARY_TYPE, default='fixed')
    base_salary = models.DecimalField('الراتب الأساسي', max_digits=14, decimal_places=2, default=Decimal('0'))

    hire_date   = models.DateField('تاريخ التعيين', null=True, blank=True)
    is_active   = models.BooleanField('نشط', default=True)
    notes       = models.TextField('ملاحظات', blank=True)

    class Meta:
        db_table = 'employees'
        verbose_name = 'موظف'
        verbose_name_plural = 'الموظفين'
        ordering = ['name']
        indexes = [
            models.Index(fields=['tenant', 'is_active']),
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.employee_id:
            last = (
                Employee.unscoped.filter(tenant=self.tenant)
                .exclude(employee_id='')
                .order_by('-id')
                .first()
            )
            next_num = 1
            if last and last.employee_id.startswith('EMP-'):
                try:
                    next_num = int(last.employee_id.split('-')[-1]) + 1
                except ValueError:
                    next_num = Employee.unscoped.filter(tenant=self.tenant).count() + 1
            self.employee_id = f'EMP-{next_num:04d}'
        super().save(*args, **kwargs)

    @property
    def pending_advances_total(self):
        return (
            self.advances.filter(status='pending')
            .aggregate(t=models.Sum('amount'))['t'] or Decimal('0')
        )


class EmployeeAdvance(TenantMixin):
    """سلفة موظف"""
    STATUS = [
        ('pending',   'قائمة'),
        ('deducted',  'مخصومة'),
        ('cancelled', 'ملغاة'),
    ]
    PAYMENT_METHOD = [('cash', 'نقدي'), ('bank', 'تحويل بنكي')]

    employee        = models.ForeignKey(
        Employee, on_delete=models.CASCADE,
        related_name='advances', verbose_name='الموظف'
    )
    amount          = models.DecimalField('المبلغ', max_digits=14, decimal_places=2)
    date            = models.DateField('التاريخ', default=timezone.localdate)
    payment_method  = models.CharField('طريقة الدفع', max_length=10, choices=PAYMENT_METHOD, default='cash')
    treasury        = models.ForeignKey(
        Treasury, on_delete=models.SET_NULL,
        null=True, blank=True, verbose_name='الخزينة / الحساب'
    )
    bank_account    = models.ForeignKey(
        BankAccount, on_delete=models.SET_NULL,
        null=True, blank=True, verbose_name='الحساب البنكي'
    )
    bank_reference  = models.CharField('رقم الحوالة', max_length=100, blank=True)
    salary_payment  = models.ForeignKey(
        'EmployeeSalaryPayment', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='advance_items', verbose_name='كشف الراتب'
    )
    status          = models.CharField('الحالة', max_length=20, choices=STATUS, default='pending')
    notes           = models.TextField('ملاحظات', blank=True)

    # Treasury / bank account movement tracking
    treasury_movement = models.OneToOneField(
        'treasury.TreasuryMovement',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='employee_advance',
        verbose_name='حركة الخزينة',
    )
    bank_account_movement = models.OneToOneField(
        'bank_accounts.BankAccountMovement',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='employee_advance',
        verbose_name='حركة الحساب البنكي',
    )

    class Meta:
        db_table = 'employee_advances'
        verbose_name = 'سلفة موظف'
        verbose_name_plural = 'سلف الموظفين'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['tenant', 'status']),
            models.Index(fields=['tenant', 'employee']),
        ]

    def __str__(self):
        return f'{self.employee.name} — {self.amount}'

    def cancel(self):
        if self.status == 'cancelled':
            return
        from django.db import transaction
        from apps.treasury.services import post_treasury_receipt
        from apps.bank_accounts.services import post_bank_account_receipt
        with transaction.atomic():
            _lock_and_check_status(self, **dict(forbidden=('cancelled',), message='هذه السلفة ملغاة بالفعل.'))
            if self.payment_method == 'cash' and self.treasury_movement and self.treasury:
                post_treasury_receipt(
                    tenant=self.tenant,
                    amount=self.amount,
                    date=timezone.localdate(),
                    reference_type='employee_advance_cancel',
                    reference_id=self.pk,
                    description=f'إلغاء سلفة {self.employee.name}',
                    treasury=self.treasury,
                )
            elif self.payment_method == 'bank' and self.bank_account_movement and self.bank_account:
                post_bank_account_receipt(
                    tenant=self.tenant,
                    amount=self.amount,
                    date=timezone.localdate(),
                    reference_type='employee_advance_cancel',
                    reference_id=self.pk,
                    description=f'إلغاء سلفة {self.employee.name}',
                    bank_account=self.bank_account,
                )
            self.status = 'cancelled'
            self.save(update_fields=['status', 'updated_at'])


class EmployeeSalaryPayment(TenantMixin):
    """كشف راتب شهري للموظف"""
    STATUS = [
        ('draft',     'مسودة'),
        ('paid',      'مدفوع'),
        ('cancelled', 'ملغى'),
    ]

    PAYMENT_METHOD = [('cash', 'نقدي'), ('bank', 'تحويل بنكي')]

    employee          = models.ForeignKey(
        Employee, on_delete=models.CASCADE,
        related_name='salary_payments', verbose_name='الموظف'
    )
    period_start      = models.DateField('من')
    period_end        = models.DateField('إلى')
    base_salary       = models.DecimalField('الراتب الأساسي', max_digits=14, decimal_places=2, default=Decimal('0'))
    bonus             = models.DecimalField('الحوافز', max_digits=14, decimal_places=2, default=Decimal('0'))
    advances_deducted = models.DecimalField('السلف المخصومة', max_digits=14, decimal_places=2, default=Decimal('0'))
    deductions        = models.DecimalField('خصومات أخرى', max_digits=14, decimal_places=2, default=Decimal('0'))
    deductions_notes  = models.TextField('تفاصيل الخصومات', blank=True)
    payment_method    = models.CharField('طريقة الدفع', max_length=10, choices=PAYMENT_METHOD, default='cash')
    treasury          = models.ForeignKey(
        Treasury, on_delete=models.SET_NULL,
        null=True, blank=True, verbose_name='الخزينة / الحساب'
    )
    bank_account      = models.ForeignKey(
        BankAccount, on_delete=models.SET_NULL,
        null=True, blank=True, verbose_name='الحساب البنكي'
    )
    bank_reference    = models.CharField('رقم الحوالة', max_length=100, blank=True)
    status            = models.CharField('الحالة', max_length=20, choices=STATUS, default='draft')
    notes             = models.TextField('ملاحظات', blank=True)

    # Treasury / bank account movement tracking
    treasury_movement = models.OneToOneField(
        'treasury.TreasuryMovement',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='employee_salary',
        verbose_name='حركة الخزينة',
    )
    bank_account_movement = models.OneToOneField(
        'bank_accounts.BankAccountMovement',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='employee_salary',
        verbose_name='حركة الحساب البنكي',
    )

    class Meta:
        db_table = 'employee_salary_payments'
        verbose_name = 'كشف راتب'
        verbose_name_plural = 'كشوف الرواتب'
        ordering = ['-period_start', '-created_at']
        indexes = [
            models.Index(fields=['tenant', 'status']),
            models.Index(fields=['tenant', 'employee']),
            models.Index(fields=['tenant', 'period_start']),
        ]

    def __str__(self):
        return f'{self.employee.name} — {self.period_start}'

    @property
    def total_due(self):
        return (
            self.base_salary
            + self.bonus
            - self.advances_deducted
            - self.deductions
        )

    def get_pending_with_salary_incentives(self):
        return self.employee.incentives.filter(
            status__in=('pending', 'paid'),
            payout='with_salary',
            date__range=(self.period_start, self.period_end),
        ).order_by('date', 'pk')

    def pay(self):
        if self.status != 'draft':
            return
        from django.db import transaction
        from django.db.models import Sum
        from apps.treasury.services import post_treasury_disbursement
        from apps.bank_accounts.services import post_bank_account_disbursement
        with transaction.atomic():
            _lock_and_check_status(self, **dict(required=('draft',), message='تم دفع هذا الكشف أو إلغاؤه من جلسة أخرى.'))
            # تحقّق أن advances_deducted/bonus/deductions (المحسوبة عند إنشاء
            # المسودة) لا تزال متّسقة مع حالة السلف/الحوافز المرتبطة فعلياً —
            # قد تتغيّر حالة سلفة أو حافز مرتبط (إلغاء يدوي مثلاً) بين إنشاء
            # المسودة ودفعها. الدفع بأرقام لا تطابق ما سيُصفَّى فعلياً كان
            # يُسبِّب تناقضاً صامتاً (الرقم المصروف يخالف ما يُعلَّم كمخصوم).
            linked_advances = self.advance_items.filter(status='pending').aggregate(t=Sum('amount'))['t'] or Decimal('0')
            if linked_advances != self.advances_deducted:
                raise ValueError(
                    f'السلف المرتبطة بهذا الكشف ({linked_advances:g}) لم تعد تطابق '
                    f'المبلغ المسجَّل ({self.advances_deducted:g}) — راجع الكشف قبل الدفع.'
                )
            linked_bonus = self.incentive_items.filter(status='pending', type='bonus').aggregate(t=Sum('amount'))['t'] or Decimal('0')
            if linked_bonus != self.bonus:
                raise ValueError(
                    f'حوافز هذا الكشف ({linked_bonus:g}) لم تعد تطابق المبلغ المسجَّل '
                    f'({self.bonus:g}) — راجع الكشف قبل الدفع.'
                )
            linked_deductions = self.incentive_items.filter(status='pending', type='deduction').aggregate(t=Sum('amount'))['t'] or Decimal('0')
            if linked_deductions != self.deductions:
                raise ValueError(
                    f'خصومات هذا الكشف ({linked_deductions:g}) لم تعد تطابق المبلغ المسجَّل '
                    f'({self.deductions:g}) — راجع الكشف قبل الدفع.'
                )

            self.status = 'paid'
            self.save(update_fields=['status', 'updated_at'])

            if self.payment_method == 'cash' and self.treasury and self.total_due > 0:
                mv = post_treasury_disbursement(
                    tenant=self.tenant,
                    amount=self.total_due,
                    date=timezone.localdate(),
                    reference_type='employee_salary',
                    reference_id=self.pk,
                    description=f'راتب {self.employee.name} — {self.period_start}',
                    treasury=self.treasury,
                )
                if mv:
                    self.treasury_movement = mv
                    self.save(update_fields=['treasury_movement', 'updated_at'])
            elif self.payment_method == 'bank' and self.bank_account and self.total_due > 0:
                mv = post_bank_account_disbursement(
                    tenant=self.tenant,
                    amount=self.total_due,
                    date=timezone.localdate(),
                    reference_type='employee_salary',
                    reference_id=self.pk,
                    description=f'راتب {self.employee.name} — {self.period_start}',
                    bank_account=self.bank_account,
                )
                if mv:
                    self.bank_account_movement = mv
                    self.save(update_fields=['bank_account_movement', 'updated_at'])

            # Mark linked advances as deducted
            self.advance_items.filter(status='pending').update(status='deducted')

            # Mark linked incentives/deductions as paid once the salary is paid.
            # يُصفَّى عبر salary_payment (الربط الفعلي الذي حدَّدته
            # create_salary_payment عند الإنشاء)، وليس بفترة تاريخية — تفادياً
            # لضمّ حوافز لم تُخصَّص فعلياً لهذا الكشف بالذات.
            self.incentive_items.filter(status='pending').update(status='paid')

    def cancel(self):
        if self.status == 'cancelled':
            return
        from django.db import transaction
        from apps.treasury.services import post_treasury_receipt
        from apps.bank_accounts.services import post_bank_account_receipt
        with transaction.atomic():
            _lock_and_check_status(self, **dict(forbidden=('cancelled',), message='هذا الكشف ملغى بالفعل.'))
            if self.payment_method == 'cash' and self.treasury_movement and self.treasury and self.total_due > 0:
                post_treasury_receipt(
                    tenant=self.tenant,
                    amount=self.total_due,
                    date=timezone.localdate(),
                    reference_type='employee_salary_cancel',
                    reference_id=self.pk,
                    description=f'إلغاء راتب {self.employee.name} — {self.period_start}',
                    treasury=self.treasury,
                )
            elif self.payment_method == 'bank' and self.bank_account_movement and self.bank_account and self.total_due > 0:
                post_bank_account_receipt(
                    tenant=self.tenant,
                    amount=self.total_due,
                    date=timezone.localdate(),
                    reference_type='employee_salary_cancel',
                    reference_id=self.pk,
                    description=f'إلغاء راتب {self.employee.name} — {self.period_start}',
                    bank_account=self.bank_account,
                )

            # Restore linked advances and incentives to pending — يُصلح تناقضاً
            # سابقاً: كان الإلغاء يُعيد السلف فقط ويترك الحوافز/الخصومات
            # المرتبطة بحالة "مدفوع" رغم عكس كامل مبلغ الراتب مالياً.
            self.advance_items.filter(status='deducted').update(
                status='pending', salary_payment=None
            )
            self.incentive_items.filter(status='paid').update(
                status='pending', salary_payment=None
            )
            self.status = 'cancelled'
            self.save(update_fields=['status', 'updated_at'])


class EmployeeIncentive(TenantMixin):
    """حافز أو خصم للموظف"""
    TYPE           = [('bonus', 'حافز'), ('deduction', 'خصم')]
    PAYOUT         = [('immediate', 'فوري'), ('with_salary', 'مع الراتب')]
    STATUS         = [('pending', 'معلق'), ('paid', 'مدفوع'), ('cancelled', 'ملغى')]
    PAYMENT_METHOD = [('cash', 'نقدي'), ('bank', 'تحويل بنكي')]

    employee        = models.ForeignKey(
        Employee, on_delete=models.CASCADE,
        related_name='incentives', verbose_name='الموظف'
    )
    type            = models.CharField('النوع', max_length=20, choices=TYPE, default='bonus')
    amount          = models.DecimalField('المبلغ', max_digits=14, decimal_places=2)
    description     = models.CharField('الوصف', max_length=255)
    payout          = models.CharField('طريقة الصرف', max_length=20, choices=PAYOUT, default='with_salary')
    payment_method  = models.CharField('طريقة الدفع', max_length=10, choices=PAYMENT_METHOD, default='cash')
    treasury        = models.ForeignKey(
        Treasury, on_delete=models.SET_NULL,
        null=True, blank=True, verbose_name='الخزينة / الحساب'
    )
    bank_account    = models.ForeignKey(
        BankAccount, on_delete=models.SET_NULL,
        null=True, blank=True, verbose_name='الحساب البنكي'
    )
    bank_reference  = models.CharField('رقم الحوالة', max_length=100, blank=True)
    status          = models.CharField('الحالة', max_length=20, choices=STATUS, default='pending')
    date            = models.DateField('التاريخ', default=timezone.localdate)
    notes           = models.TextField('ملاحظات', blank=True)
    salary_payment  = models.ForeignKey(
        'EmployeeSalaryPayment', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='incentive_items', verbose_name='كشف الراتب'
    )

    # Treasury / bank account movement tracking
    treasury_movement = models.OneToOneField(
        'treasury.TreasuryMovement',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='employee_incentive',
        verbose_name='حركة الخزينة',
    )
    bank_account_movement = models.OneToOneField(
        'bank_accounts.BankAccountMovement',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='employee_incentive',
        verbose_name='حركة الحساب البنكي',
    )

    class Meta:
        db_table = 'employee_incentives'
        verbose_name = 'حافز / خصم'
        verbose_name_plural = 'الحوافز والخصومات'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['tenant', 'type']),
            models.Index(fields=['tenant', 'status']),
            models.Index(fields=['tenant', 'employee']),
        ]

    def __str__(self):
        return f'{self.get_type_display()} — {self.employee.name} — {self.amount}'

    def pay(self):
        """دفع الحافز فوراً من الخزينة أو الحساب البنكي (للحوافز الفورية فقط)"""
        if self.status != 'pending' or self.type != 'bonus':
            return
        from django.db import transaction
        from apps.treasury.services import post_treasury_disbursement
        from apps.bank_accounts.services import post_bank_account_disbursement
        with transaction.atomic():
            _lock_and_check_status(self, **dict(required=('pending',), message='تم دفع هذا الحافز أو إلغاؤه من جلسة أخرى.'))
            self.status = 'paid'
            self.save(update_fields=['status', 'updated_at'])

            if self.payment_method == 'cash' and self.treasury:
                mv = post_treasury_disbursement(
                    tenant=self.tenant,
                    amount=self.amount,
                    date=timezone.localdate(),
                    reference_type='employee_incentive',
                    reference_id=self.pk,
                    description=f'حافز {self.employee.name} — {self.description}',
                    treasury=self.treasury,
                )
                if mv:
                    self.treasury_movement = mv
                    self.save(update_fields=['treasury_movement', 'updated_at'])
            elif self.payment_method == 'bank' and self.bank_account:
                mv = post_bank_account_disbursement(
                    tenant=self.tenant,
                    amount=self.amount,
                    date=timezone.localdate(),
                    reference_type='employee_incentive',
                    reference_id=self.pk,
                    description=f'حافز {self.employee.name} — {self.description}',
                    bank_account=self.bank_account,
                )
                if mv:
                    self.bank_account_movement = mv
                    self.save(update_fields=['bank_account_movement', 'updated_at'])

    def cancel(self):
        if self.status == 'cancelled':
            return
        from django.db import transaction
        from apps.treasury.services import post_treasury_receipt
        from apps.bank_accounts.services import post_bank_account_receipt
        with transaction.atomic():
            _lock_and_check_status(self, **dict(forbidden=('cancelled',), message='هذا الحافز ملغى بالفعل.'))
            if self.payment_method == 'cash' and self.treasury_movement and self.treasury and self.type == 'bonus':
                post_treasury_receipt(
                    tenant=self.tenant,
                    amount=self.amount,
                    date=timezone.localdate(),
                    reference_type='employee_incentive_cancel',
                    reference_id=self.pk,
                    description=f'إلغاء حافز {self.employee.name} — {self.description}',
                    treasury=self.treasury,
                )
            elif self.payment_method == 'bank' and self.bank_account_movement and self.bank_account and self.type == 'bonus':
                post_bank_account_receipt(
                    tenant=self.tenant,
                    amount=self.amount,
                    date=timezone.localdate(),
                    reference_type='employee_incentive_cancel',
                    reference_id=self.pk,
                    description=f'إلغاء حافز {self.employee.name} — {self.description}',
                    bank_account=self.bank_account,
                )
            self.status = 'cancelled'
            self.save(update_fields=['status', 'updated_at'])
