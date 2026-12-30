"""
تقارير المبيعات
================

يحتوي على الدوال المساعدة لإنشاء تقارير مختلفة:
  - ملخص المبيعات (بالفترة، الإجمالي، المتوسط)
  - المبيعات حسب العميل
  - المبيعات حسب المنتج
  - المبيعات حسب التاريخ (يومي / أسبوعي / شهري)
"""

from apps.core.utils import BranchLabelMixin
from datetime import datetime, timedelta
from decimal import Decimal
from django.db.models import Sum, Count, F, Q
from django.utils import timezone

from .models import SaleInvoice, SaleInvoiceLine, SaleReturn, SalePayment, CustomerLedger


def format_number(value, decimals=2):
    """تنسيق الرقم بالفواصل الإنجليزية (فاصلة عشرية نقطة، فاصلة الآلاف فاصلة)"""
    try:
        if decimals == 0:
            return f"{int(value):,}"
        else:
            return f"{float(value):,.{decimals}f}"
    except (ValueError, TypeError):
        return str(value)


class SalesReportGenerator(BranchLabelMixin):
    """فئة شاملة لإنشاء تقارير المبيعات"""
    
    def __init__(self, tenant, start_date=None, end_date=None, branch=None):
        self.tenant = tenant
        self.branch = branch
        self.start_date = start_date or (timezone.localdate() - timedelta(days=30))
        self.end_date = end_date or timezone.localdate()
        
    def get_summary_report(self):
        """تقرير ملخص المبيعات — مع قائمة الفواتير التفصيلية"""
        from apps.core.utils import filter_by_branch_strict
        invoices = filter_by_branch_strict(SaleInvoice.objects.filter(
            tenant=self.tenant,
            status__in=SaleInvoice.REVENUE_STATUSES,
            invoice_date__gte=self.start_date,
            invoice_date__lte=self.end_date
        ), self.branch).select_related('customer').prefetch_related('lines').order_by('-invoice_date')

        total_amount = Decimal('0')
        total_tax = Decimal('0')
        total_quantity = Decimal('0')
        total_count = 0
        details = []

        for invoice in invoices:
            inv_qty = Decimal('0')
            for line in invoice.lines.all():
                inv_qty += line.quantity or 0
                total_quantity += line.quantity or 0
            total_amount += invoice.grand_total or 0
            total_tax += invoice.tax_amount or 0
            total_count += 1
            details.append({
                'invoice_number': invoice.invoice_number,
                'invoice_date': invoice.invoice_date,
                'customer_name': self._party(invoice.customer, '—'),
                'total_quantity': format_number(float(inv_qty), 2),
                'grand_total': format_number(float(invoice.grand_total or 0), 2),
            })

        return {
            'period': {'start': self.start_date, 'end': self.end_date},
            'summary': {
                'invoice_count': format_number(total_count, 0),
                'total_quantity': format_number(float(total_quantity), 2),
                'total_amount': format_number(float(total_amount), 2),
                'total_tax': format_number(float(total_tax), 2),
                'avg_invoice_amount': format_number(float(total_amount / total_count) if total_count > 0 else 0, 2),
            },
            'details': details,
        }
    
    def get_by_customer_report(self, customer_id=None):
        """تقرير المبيعات حسب العميل"""
        from apps.core.utils import filter_by_branch_strict
        from apps.customers.models import Customer
        # If a specific customer is requested, return invoice-level details
        if customer_id:
            try:
                customer = Customer.objects.get(tenant=self.tenant, id=customer_id)
            except Customer.DoesNotExist:
                return {'period': {'start': self.start_date, 'end': self.end_date}, 'data': []}

            invoices = filter_by_branch_strict(customer.sale_invoices.filter(
                status__in=SaleInvoice.REVENUE_STATUSES,
                invoice_date__gte=self.start_date,
                invoice_date__lte=self.end_date
            ), self.branch).prefetch_related('lines')

            detail_rows = []
            for invoice in invoices:
                total_quantity = Decimal('0')
                for line in invoice.lines.all():
                    total_quantity += line.quantity or 0

                # count distinct items in the invoice (عدد الأصناف)
                try:
                    item_count = invoice.lines.values_list('item', flat=True).distinct().count()
                except Exception:
                    # Fallback if queryset not available
                    item_count = len({l.item_id for l in invoice.lines.all()})

                detail_rows.append({
                    'invoice_id': invoice.id,
                    'invoice_number': invoice.invoice_number,
                    'invoice_date': invoice.invoice_date,
                    'item_count': format_number(item_count, 0),
                    'total_quantity': format_number(float(total_quantity), 2),
                    'grand_total': format_number(float(invoice.grand_total or 0), 2),
                })

            return {
                'period': {'start': self.start_date, 'end': self.end_date},
                'customer': {'id': customer.id, 'name': self._party(customer)},
                'data': detail_rows
            }

        # Default: aggregated per-customer — تجميع واحد في القاعدة (KT-32: كان استعلامين أو أكثر لكل عميل)
        from django.db.models import Count, Sum
        invoices = filter_by_branch_strict(SaleInvoice.objects.filter(
            tenant=self.tenant, customer__isnull=False,
            status__in=SaleInvoice.REVENUE_STATUSES,
            invoice_date__gte=self.start_date,
            invoice_date__lte=self.end_date,
        ), self.branch)
        if self.branch is not None:
            invoices = invoices.filter(customer__branch=self.branch)
        totals = {r['customer_id']: r for r in invoices.values('customer_id').annotate(
            n=Count('id'), amount=Sum('grand_total'))}
        quantities = dict(SaleInvoiceLine.objects.filter(invoice__in=invoices).values('invoice__customer_id')
                          .annotate(q=Sum('quantity')).values_list('invoice__customer_id', 'q'))
        customers = Customer.objects.in_bulk(list(totals))

        data = []
        for cid, row in totals.items():
            total_amount = row['amount'] or Decimal('0')
            count = row['n']
            data.append({
                'customer_id': cid,
                'customer_name': self._party(customers.get(cid)),
                'invoice_count': format_number(count, 0),
                'total_quantity': format_number(float(quantities.get(cid) or 0), 2),
                'total_amount': format_number(float(total_amount), 2),
                'avg_invoice_amount': format_number(float(total_amount / count) if count else 0, 2),
                '_sort': total_amount,
            })
        # ترتيب رقمي (كان بالنص المنسّق فيأتي 9,000 قبل 10,000)
        data.sort(key=lambda x: x.pop('_sort'), reverse=True)
        return {
            'period': {'start': self.start_date, 'end': self.end_date},
            'data': data,
        }

    def get_by_item_report(self, item_id=None):
        """تقرير المبيعات حسب المنتج — يدعم التفصيل لمنتج واحد"""
        from apps.core.utils import filter_by_branch_strict
        from apps.items.models import Item

        if item_id:
            try:
                item = Item.objects.get(tenant=self.tenant, id=item_id)
            except Item.DoesNotExist:
                return {'period': {'start': self.start_date, 'end': self.end_date}, 'item': None, 'data': [], 'summary': {}}

            lines = filter_by_branch_strict(item.sale_lines.filter(
                invoice__status__in=SaleInvoice.REVENUE_STATUSES,
                invoice__invoice_date__gte=self.start_date,
                invoice__invoice_date__lte=self.end_date
            ), self.branch, field='invoice__stock__branch').select_related('invoice', 'invoice__customer').order_by('-invoice__invoice_date')

            data = []
            total_qty = Decimal('0')
            total_amount = Decimal('0')
            for line in lines:
                qty = line.quantity or Decimal('0')
                price = line.unit_price or Decimal('0')
                subtotal = qty * price
                total_qty += qty
                total_amount += subtotal
                data.append({
                    'invoice_number': line.invoice.invoice_number,
                    'invoice_date': line.invoice.invoice_date,
                    'customer_name': self._party(line.invoice.customer, '—'),
                    'quantity': format_number(float(qty), 2),
                    'unit_price': format_number(float(price), 2),
                    'line_total': format_number(float(subtotal), 2),
                })

            return {
                'period': {'start': self.start_date, 'end': self.end_date},
                'item': {'id': item.id, 'name': item.name, 'unit': item.unit.name if item.unit else ''},
                'summary': {
                    'total_quantity': format_number(float(total_qty), 2),
                    'total_amount': format_number(float(total_amount), 2),
                },
                'data': data,
            }

        # تجميع واحد في القاعدة (KT-32: كان استعلامين أو أكثر لكل صنف)
        from django.db.models import Count, DecimalField, ExpressionWrapper, F, Sum
        lines = filter_by_branch_strict(SaleInvoiceLine.objects.filter(
            invoice__tenant=self.tenant,
            invoice__status__in=SaleInvoice.REVENUE_STATUSES,
            invoice__invoice_date__gte=self.start_date,
            invoice__invoice_date__lte=self.end_date,
        ), self.branch, field='invoice__stock__branch')
        amount_expr = ExpressionWrapper(F('quantity') * F('unit_price'),
                                        output_field=DecimalField(max_digits=28, decimal_places=6))
        rows = lines.values('item_id').annotate(q=Sum('quantity'), amount=Sum(amount_expr), n=Count('id'))
        items = Item.objects.select_related('unit').in_bulk([r['item_id'] for r in rows])

        data = []
        for r in rows:
            item = items.get(r['item_id'])
            if item is None:
                continue
            total_quantity = r['q'] or Decimal('0')
            total_amount = r['amount'] or Decimal('0')
            data.append({
                'item_id': item.id,
                'item_name': item.name,
                'unit': item.unit.name if item.unit else '',
                'quantity_sold': format_number(float(total_quantity), 2),
                'total_amount': format_number(float(total_amount), 2),
                'avg_unit_price': format_number(float(total_amount / total_quantity) if total_quantity > 0 else 0, 2),
                'sale_lines': format_number(r['n'], 0),
                '_sort': total_amount,
            })
        data.sort(key=lambda x: x.pop('_sort'), reverse=True)   # ترتيب رقمي لا نصي
        return {
            'period': {'start': self.start_date, 'end': self.end_date},
            'item': None,
            'data': data,
        }

    def get_by_date_report(self, group_by='day'):
        """تقرير المبيعات حسب التاريخ (يومي/أسبوعي/شهري)"""
        from apps.core.utils import filter_by_branch_strict
        invoices = filter_by_branch_strict(SaleInvoice.objects.filter(
            tenant=self.tenant,
            status__in=SaleInvoice.REVENUE_STATUSES,
            invoice_date__gte=self.start_date,
            invoice_date__lte=self.end_date
        ), self.branch).order_by('invoice_date').prefetch_related('lines')
        
        data = {}
        
        for invoice in invoices:
            if group_by == 'day':
                key = invoice.invoice_date.strftime('%Y-%m-%d')
                label = invoice.invoice_date.strftime('%d/%m/%Y')
            elif group_by == 'week':
                # Get week starting date
                start = invoice.invoice_date - timedelta(days=invoice.invoice_date.weekday())
                key = start.strftime('%Y-W%W')
                label = f"Week {start.strftime('%W/%Y')}"
            else:  # month
                key = invoice.invoice_date.strftime('%Y-%m')
                label = invoice.invoice_date.strftime('%B %Y')
            
            if key not in data:
                data[key] = {
                    'label': label,
                    'invoice_count': 0,
                    'total_amount': Decimal('0'),
                    'total_quantity': Decimal('0'),
                }
            
            data[key]['invoice_count'] += 1
            data[key]['total_amount'] += invoice.grand_total or 0
            for line in invoice.lines.all():
                data[key]['total_quantity'] += line.quantity or 0
        
        # Convert to list
        result = []
        for key in sorted(data.keys()):
            entry = data[key]
            entry['invoice_count'] = format_number(entry['invoice_count'], 0)
            entry['total_amount'] = format_number(float(entry['total_amount']), 2)
            entry['total_quantity'] = format_number(float(entry['total_quantity']), 2)
            result.append(entry)
        
        return {
            'period': {'start': self.start_date, 'end': self.end_date},
            'group_by': group_by,
            'data': result
        }

    def get_customer_statement(self, customer_id):
        """كشف حساب عميل — CustomerLedger مرتبة بالتاريخ"""
        from apps.customers.models import Customer
        try:
            customer = Customer.objects.get(pk=customer_id, tenant=self.tenant)
        except Customer.DoesNotExist:
            return None
        # self.branch يُمرَّر للمُنشئ لكن لم يكن يُستخدم هنا فعلياً — نفس ثغرة
        # IDOR عبر الفرع المكتشفة في TreasuryReportGenerator.get_statement_report/
        # BankAccountReportGenerator.get_statement_report: مستخدم بفرع يقدر يمرر
        # customer_id لعميل فرع آخر ويحصل على كشف حسابه كاملاً.
        if self.branch is not None and customer.branch != self.branch:
            return None

        # running_balance المخزَّن لا يشمل الرصيد الافتتاحي (راجع sync_engine/recompute.py)، وترتيبه بالإدخال لا بالتاريخ؛
        # فالرصيد في أي تاريخ = الافتتاحي + مجموع القيود حتى ذلك التاريخ.
        def balance_until(**until):
            moved = CustomerLedger.objects.filter(tenant=self.tenant, customer=customer, **until).aggregate(s=Sum('amount'))['s']
            return float((customer.opening_balance or 0) + (moved or 0))

        opening_balance = balance_until(entry_date__lt=self.start_date)

        all_entries = list(CustomerLedger.objects.filter(
            tenant=self.tenant,
            customer=customer,
            entry_date__gte=self.start_date,
            entry_date__lte=self.end_date,
        ).order_by('entry_date', 'id'))

        from apps.sales.services import build_customer_statement_timeline
        entry_type_labels = dict(CustomerLedger.ENTRY_TYPE_CHOICES)
        entries = build_customer_statement_timeline(self.tenant, all_entries)

        customer_opening = float(customer.opening_balance or 0)

        data = [{
            'entry_date': self.start_date,
            'entry_type': 'رصيد افتتاحي',
            'entry_type_key': 'opening',
            'amount': format_number(opening_balance, 2),
            'running_balance': format_number(opening_balance, 2),
            'notes': 'رصيد أول المدة',
            'is_edited': False,
        }]
        for e in entries:
            bal = float(e.running_balance) + customer_opening
            data.append({
                'entry_date': e.entry_date,
                'entry_type': entry_type_labels.get(e.entry_type, e.entry_type),
                'entry_type_key': e.entry_type,
                'amount': format_number(abs(float(e.amount)), 2),
                'running_balance': format_number(bal, 2),
                'notes': e.notes,
                'is_edited': e.is_edited,
                'is_reversal': e.is_reversal,
            })

        # الإجماليات من صافي كل مستند داخل الفترة، فيبقى: أول المدة + المديونية − المدفوعات = الختامي
        nets = {}
        for e in all_entries:
            key = (e.reference_type, e.reference_id, e.entry_type) if e.reference_type and e.reference_id else e.id
            nets[key] = nets.get(key, Decimal('0')) + e.amount
        total_debit = float(sum(n for n in nets.values() if n > 0))
        total_credit = float(-sum(n for n in nets.values() if n < 0))
        closing_balance = balance_until(entry_date__lte=self.end_date)

        return {
            'customer': customer,
            'period': {'start': self.start_date, 'end': self.end_date},
            'summary': {
                'opening_balance': format_number(opening_balance, 2),
                'total_debit': format_number(total_debit, 2),
                'total_credit': format_number(total_credit, 2),
                'closing_balance': format_number(closing_balance, 2),
            },
            'data': data,
        }

    def get_customer_balances(self):
        """أرصدة العملاء — آخر رصيد تراكمي لكل عميل"""
        from apps.customers.models import Customer
        from django.db.models import Max

        from django.db.models import OuterRef, Subquery
        # آخر رصيد تراكمي لكل عميل باستعلام فرعي واحد (KT-32: كان استعلاماً لكل عميل)
        last_balance = (CustomerLedger.objects.filter(tenant=self.tenant, customer=OuterRef('pk'))
                        .order_by('-entry_date', '-id').values('running_balance')[:1])
        customers = (Customer.objects.for_tenant(self.tenant).for_branch(self.branch, strict=True)
                     .annotate(last_balance=Subquery(last_balance)).order_by('name'))
        data = []
        for c in customers:
            balance = float(c.last_balance) if c.last_balance is not None else float(c.opening_balance)
            data.append({
                'code': c.code,
                'name': self._party(c),
                'phone': c.phone,
                'credit_limit': format_number(float(c.credit_limit), 2),
                'balance': format_number(balance, 2),
                'balance_raw': balance,
            })

        total_balance = sum(r['balance_raw'] for r in data)
        total_debtors = sum(1 for r in data if r['balance_raw'] > 0)
        return {
            'data': data,
            'summary': {
                'total_customers': format_number(len(data), 0),
                'total_debtors': format_number(total_debtors, 0),
                'total_balance': format_number(total_balance, 2),
            },
        }

    def get_payments_report(self, customer_id=None):
        """تقرير مدفوعات العملاء (CustomerLedger entry_type=payment) بالفترة"""
        from apps.core.utils import filter_by_branch_strict
        METHOD_LABELS = {
            'customer_payment_cash': ('نقداً', 'cash'),
            'customer_payment_bank': ('بنكي', 'bank'),
            'sale_payment':          ('دفعة فاتورة', 'invoice'),
        }

        qs = filter_by_branch_strict(CustomerLedger.objects.filter(
            tenant=self.tenant,
            entry_type='payment',
            entry_date__gte=self.start_date,
            entry_date__lte=self.end_date,
            is_reversal=False,
        ), self.branch, field='customer__branch').select_related('customer').order_by('-entry_date', '-id')

        if customer_id:
            qs = qs.filter(customer_id=customer_id)

        data = []
        total_cash = total_bank = 0.0
        for e in qs:
            method_label, method_key = METHOD_LABELS.get(e.reference_type, ('—', 'other'))
            amt = abs(float(e.amount))
            if method_key == 'cash':
                total_cash += amt
            elif method_key == 'bank':
                total_bank += amt
            data.append({
                'payment_date': e.entry_date,
                'customer_name': self._party(e.customer, '—'),
                'payment_method': method_label,
                'payment_method_key': method_key,
                'amount': format_number(amt, 2),
                'notes': e.notes or '—',
            })

        return {
            'period': {'start': self.start_date, 'end': self.end_date},
            'summary': {
                'payment_count': format_number(len(data), 0),
                'total_cash': format_number(total_cash, 2),
                'total_bank': format_number(total_bank, 2),
                'total_amount': format_number(total_cash + total_bank, 2),
            },
            'data': data,
        }

    def get_returns_report(self):
        """تقرير مرتجعات المبيعات — صف لكل منتج مُرتجَع"""
        from apps.core.utils import filter_by_branch_strict
        returns = filter_by_branch_strict(SaleReturn.objects.filter(
            tenant=self.tenant,
            status='confirmed',
            return_date__gte=self.start_date,
            return_date__lte=self.end_date,
        ), self.branch, field='original_invoice__stock__branch').select_related('original_invoice', 'original_invoice__customer').prefetch_related('lines__item').order_by('-return_date')

        data = []
        total_returned = Decimal('0')
        for r in returns:
            for line in r.lines.all():
                data.append({
                    'return_date': r.return_date,
                    'return_number': r.return_number,
                    'invoice_number': r.original_invoice.invoice_number,
                    'customer_name': self._party(r.original_invoice.customer, '—'),
                    'item_name': line.item.name,
                    'returned_quantity': format_number(float(line.returned_quantity), 2),
                    'unit_price': format_number(float(line.unit_price), 2),
                    'line_total': format_number(float(line.line_total), 2),
                    'refund_method': r.get_refund_method_display(),
                })
                total_returned += line.line_total

        return {
            'period': {'start': self.start_date, 'end': self.end_date},
            'summary': {
                'return_count': format_number(returns.count(), 0),
                'total_returned': format_number(float(total_returned), 2),
            },
            'data': data,
        }

    def get_by_user_report(self, user_id=None):
        """تقرير المبيعات حسب المستخدم/البائع"""
        from collections import defaultdict
        from apps.core.utils import filter_by_branch_strict

        base_qs = filter_by_branch_strict(SaleInvoice.objects.filter(
            tenant=self.tenant,
            status__in=SaleInvoice.REVENUE_STATUSES,
            invoice_date__gte=self.start_date,
            invoice_date__lte=self.end_date,
        ), self.branch).select_related('customer', 'created_by').order_by('-invoice_date')

        if user_id:
            from django.db.models import Sum
            invoices = base_qs.filter(created_by_id=user_id).annotate(qty_sum=Sum('lines__quantity'))
            user_obj = invoices.first().created_by if invoices.exists() else None
            data = []
            total = Decimal('0')
            for inv in invoices:
                data.append({
                    'invoice_number': inv.invoice_number,
                    'invoice_date': inv.invoice_date,
                    'customer_name': self._party(inv.customer, '—'),
                    # كان العمود فارغاً في الصفحة والتصدير يعطي خطأ 500 (اختبار خطاب)
                    'total_quantity': format_number(float(inv.qty_sum or 0), 2),
                    'grand_total': format_number(float(inv.grand_total or 0), 2),
                })
                total += inv.grand_total or 0
            return {
                'period': {'start': self.start_date, 'end': self.end_date},
                'user': {'id': user_id, 'name': self._labeled(str(user_obj), user_obj) if user_obj else '—'},
                'summary': {
                    'invoice_count': format_number(len(data), 0),
                    'total_amount': format_number(float(total), 2),
                },
                'data': data,
            }

        agg = defaultdict(lambda: {'invoice_count': 0, 'total_amount': Decimal('0'), 'user_name': '—'})
        for inv in base_qs:
            uid = inv.created_by_id or 0
            agg[uid]['user_name'] = self._labeled(str(inv.created_by), inv.created_by) if inv.created_by else '—'
            agg[uid]['invoice_count'] += 1
            agg[uid]['total_amount'] += inv.grand_total or 0

        data = [
            {
                'user_id': uid,
                'user_name': v['user_name'],
                'invoice_count': format_number(v['invoice_count'], 0),
                'total_amount': format_number(float(v['total_amount']), 2),
                'avg_invoice_amount': format_number(
                    float(v['total_amount'] / v['invoice_count']) if v['invoice_count'] else 0, 2),
            }
            for uid, v in sorted(agg.items(), key=lambda x: x[1]['total_amount'], reverse=True)
        ]
        return {
            'period': {'start': self.start_date, 'end': self.end_date},
            'user': None,
            'data': data,
        }

    def get_profit_margin_report(self, item_id=None):
        """تقرير هامش الربح لكل منتج — الإيراد مقابل التكلفة"""
        from apps.core.utils import filter_by_branch_strict
        from apps.items.models import Item

        base_lines = filter_by_branch_strict(SaleInvoiceLine.objects.filter(
            invoice__tenant=self.tenant,
            invoice__status__in=SaleInvoice.REVENUE_STATUSES,
            invoice__invoice_date__gte=self.start_date,
            invoice__invoice_date__lte=self.end_date,
        ), self.branch, field='invoice__stock__branch').select_related('invoice', 'invoice__customer', 'item')

        if item_id:
            try:
                item = Item.objects.get(tenant=self.tenant, id=item_id)
            except Item.DoesNotExist:
                return {'period': {'start': self.start_date, 'end': self.end_date}, 'item': None, 'data': [], 'summary': {}}

            lines = base_lines.filter(item=item).order_by('-invoice__invoice_date')
            data = []
            total_qty = Decimal('0')
            total_revenue = Decimal('0')
            total_cogs = Decimal('0')
            for line in lines:
                qty = (line.quantity or Decimal('0')) - (line.returned_quantity or Decimal('0'))
                price = line.unit_price or Decimal('0')
                cost = line.cost_price_snapshot if line.cost_price_snapshot else (line.item.cost_price or Decimal('0'))
                revenue = qty * price
                cogs = qty * cost
                profit = revenue - cogs
                margin = (profit / revenue * 100) if revenue else Decimal('0')
                total_qty += qty
                total_revenue += revenue
                total_cogs += cogs
                data.append({
                    'invoice_number': line.invoice.invoice_number,
                    'invoice_date': line.invoice.invoice_date,
                    'customer_name': self._party(line.invoice.customer, '—'),
                    'quantity': format_number(float(qty), 2),
                    'unit_price': format_number(float(price), 2),
                    'unit_cost': format_number(float(cost), 2),
                    'revenue': format_number(float(revenue), 2),
                    'cogs': format_number(float(cogs), 2),
                    'profit': format_number(float(profit), 2),
                    'margin': format_number(float(margin), 1),
                    'profit_raw': float(profit),
                })
            total_profit = total_revenue - total_cogs
            total_margin = (total_profit / total_revenue * 100) if total_revenue else Decimal('0')
            return {
                'period': {'start': self.start_date, 'end': self.end_date},
                'item': {'id': item.id, 'name': item.name},
                'summary': {
                    'total_quantity': format_number(float(total_qty), 2),
                    'total_revenue': format_number(float(total_revenue), 2),
                    'total_cogs': format_number(float(total_cogs), 2),
                    'total_profit': format_number(float(total_profit), 2),
                    'avg_margin': format_number(float(total_margin), 1),
                    'total_profit_raw': float(total_profit),
                },
                'data': data,
            }

        from collections import defaultdict
        agg = defaultdict(lambda: {
            'item_name': '', 'unit': '', 'cost_price': Decimal('0'),
            'total_qty': Decimal('0'), 'total_revenue': Decimal('0'), 'total_cogs': Decimal('0'),
        })
        for line in base_lines.prefetch_related('item__item_units', 'item__unit'):
            iid = line.item_id
            if not agg[iid]['item_name']:
                agg[iid]['item_name'] = line.item.name
                units = sorted(line.item.item_units.all(), key=lambda u: u.factor)   # من الذاكرة لا استعلام لكل بند
                agg[iid]['unit'] = units[0].name if units else (line.item.unit.name if line.item.unit else '')
            qty = (line.quantity or Decimal('0')) - (line.returned_quantity or Decimal('0'))
            price = line.unit_price or Decimal('0')
            cost = line.cost_price_snapshot if line.cost_price_snapshot else (line.item.cost_price or Decimal('0'))
            agg[iid]['cost_price'] = cost
            agg[iid]['total_qty'] += qty
            agg[iid]['total_revenue'] += qty * price
            agg[iid]['total_cogs'] += qty * cost

        data = []
        for iid, v in agg.items():
            rev = v['total_revenue']
            cogs = v['total_cogs']
            profit = rev - cogs
            margin = (profit / rev * 100) if rev else Decimal('0')
            data.append({
                'item_id': iid,
                'item_name': v['item_name'],
                'unit': v['unit'],
                'total_qty': format_number(float(v['total_qty']), 2),
                'total_revenue': format_number(float(rev), 2),
                'total_cogs': format_number(float(cogs), 2),
                'gross_profit': format_number(float(profit), 2),
                'gross_margin': format_number(float(margin), 1),
                'gross_profit_raw': float(profit),
                'gross_margin_raw': float(margin),
            })

        data.sort(key=lambda x: x['gross_profit_raw'], reverse=True)
        return {
            'period': {'start': self.start_date, 'end': self.end_date},
            'item': None,
            'data': data,
        }

    def get_by_payment_method_report(self):
        """تقرير المبيعات حسب طريقة الدفع"""
        from collections import defaultdict
        from apps.core.utils import filter_by_branch_strict

        payments = filter_by_branch_strict(SalePayment.objects.filter(
            tenant=self.tenant,
            payment_date__gte=self.start_date,
            payment_date__lte=self.end_date,
            is_reversed=False,
        ), self.branch, field='invoice__stock__branch').select_related('invoice')

        method_agg = defaultdict(lambda: {'label': '', 'count': 0, 'total': Decimal('0')})
        for p in payments:
            key = p.payment_method
            method_agg[key]['label'] = p.get_payment_method_display()
            method_agg[key]['count'] += 1
            method_agg[key]['total'] += p.amount or Decimal('0')

        rows = []
        grand_total = Decimal('0')
        for key, v in sorted(method_agg.items()):
            grand_total += v['total']
            rows.append({
                'method_key': key,
                'method_label': v['label'],
                'payment_count': format_number(v['count'], 0),
                'total_amount': format_number(float(v['total']), 2),
                'total_raw': float(v['total']),
            })

        invoices = filter_by_branch_strict(SaleInvoice.objects.filter(
            tenant=self.tenant,
            status__in=SaleInvoice.REVENUE_STATUSES,
            invoice_date__gte=self.start_date,
            invoice_date__lte=self.end_date,
        ), self.branch)
        total_invoiced = sum(float(inv.grand_total or 0) for inv in invoices)
        total_paid = float(grand_total)
        outstanding = total_invoiced - total_paid

        return {
            'period': {'start': self.start_date, 'end': self.end_date},
            'summary': {
                'total_invoiced': format_number(total_invoiced, 2),
                'total_paid': format_number(total_paid, 2),
                'outstanding': format_number(outstanding, 2),
                'outstanding_raw': outstanding,
                'payment_count': format_number(payments.count(), 0),
            },
            'data': rows,
        }


class IncomeStatementGenerator:
    """قائمة الدخل (الإيرادات مقابل المصروفات)"""

    def __init__(self, tenant, start_date=None, end_date=None, branch=None):
        from datetime import timedelta
        self.tenant = tenant
        self.branch = branch
        self.start_date = start_date or (timezone.localdate() - timedelta(days=30))
        self.end_date = end_date or timezone.localdate()

    def get_report(self):
        from decimal import Decimal
        from apps.core.utils import filter_by_branch_strict
        from apps.expenses.models import Expense

        # Revenue: confirmed sale invoices
        invoices = filter_by_branch_strict(SaleInvoice.objects.filter(
            tenant=self.tenant,
            status__in=SaleInvoice.REVENUE_STATUSES,
            invoice_date__gte=self.start_date,
            invoice_date__lte=self.end_date,
        ), self.branch)
        total_revenue = sum(float(inv.grand_total or 0) for inv in invoices)
        total_tax = sum(float(inv.tax_amount or 0) for inv in invoices)
        invoice_count = invoices.count()

        # Returns deducted from revenue
        returns = filter_by_branch_strict(SaleReturn.objects.filter(
            tenant=self.tenant,
            status='confirmed',
            return_date__gte=self.start_date,
            return_date__lte=self.end_date,
        ), self.branch, field='original_invoice__stock__branch')
        total_returns = sum(float(r.total_returned or 0) for r in returns)
        net_revenue = total_revenue - total_returns

        # Expenses: confirmed expenses
        expenses = Expense.objects.for_tenant(self.tenant).for_branch(self.branch, strict=True).filter(
            status='confirmed',
            expense_date__gte=self.start_date,
            expense_date__lte=self.end_date,
        )
        total_expenses = float(expenses.aggregate(t=__import__('django').db.models.Sum('amount'))['t'] or 0)

        # COGS: actual cost of goods sold (cost_price_snapshot × qty from confirmed sale lines)
        from django.db.models import Sum, F, ExpressionWrapper, DecimalField
        from .models import SaleInvoiceLine
        cogs_qs = filter_by_branch_strict(SaleInvoiceLine.objects.filter(
            tenant=self.tenant,
            invoice__status__in=SaleInvoice.REVENUE_STATUSES,
            invoice__invoice_date__gte=self.start_date,
            invoice__invoice_date__lte=self.end_date,
        ), self.branch, field='invoice__stock__branch').aggregate(
            total=Sum(
                ExpressionWrapper((F('quantity') - F('returned_quantity')) * F('cost_price_snapshot'), output_field=DecimalField())
            )
        )
        total_purchases = float(cogs_qs['total'] or 0)

        gross_profit = net_revenue - total_purchases
        net_profit = gross_profit - total_expenses

        # Expense breakdown by category
        from apps.expenses.models import ExpenseCategory
        from django.db.models import Sum
        expense_by_cat = []
        for cat in ExpenseCategory.objects.filter(tenant=self.tenant).order_by('name'):
            cat_total = float(
                expenses.filter(category=cat).aggregate(t=Sum('amount'))['t'] or 0
            )
            if cat_total > 0:
                expense_by_cat.append({'name': cat.name, 'amount': format_number(cat_total, 2)})

        uncat = float(expenses.filter(category=None).aggregate(t=Sum('amount'))['t'] or 0)
        if uncat > 0:
            expense_by_cat.append({'name': 'مصروفات متنوعة', 'amount': format_number(uncat, 2)})

        return {
            'period': {'start': self.start_date, 'end': self.end_date},
            'revenue': {
                'gross_revenue': format_number(total_revenue, 2),
                'total_returns': format_number(total_returns, 2),
                'net_revenue': format_number(net_revenue, 2),
                'invoice_count': format_number(invoice_count, 0),
                'total_tax': format_number(total_tax, 2),
            },
            'cost': {
                'total_purchases': format_number(total_purchases, 2),
                'gross_profit': format_number(gross_profit, 2),
                'gross_margin': format_number((gross_profit / net_revenue * 100) if net_revenue else 0, 1),
            },
            'expenses': {
                'total_expenses': format_number(total_expenses, 2),
                'breakdown': expense_by_cat,
            },
            'bottom_line': {
                'net_profit': format_number(net_profit, 2),
                'net_profit_raw': net_profit,
                'net_margin': format_number((net_profit / net_revenue * 100) if net_revenue else 0, 1),
            },
        }
