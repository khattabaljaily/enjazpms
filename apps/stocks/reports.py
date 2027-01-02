"""
تقارير المخزن
================

يحتوي على الدوال المساعدة لإنشاء تقارير مختلفة:
  - ملخص المخزن (إجمالي الكميات والقيمة)
  - المخزن حسب المنتج
  - المخزن حسب الفئة
  - المخزن حسب الموقع (المخزن)
"""

from apps.core.utils import BranchLabelMixin
from decimal import Decimal
from django.core.paginator import Paginator
from django.db.models import Sum, Count, F, Q
from django.utils import timezone

from datetime import timedelta
from django.utils import timezone as tz

from .models import StockQuantity, Stock
from apps.items.models import Item
from apps.sales.models import StockMovement


def format_number(value, decimals=2):
    try:
        if decimals == 0:
            return f"{int(value):,}"
        return f"{float(value):,.{decimals}f}"
    except (ValueError, TypeError):
        return str(value)


class StocksReportGenerator(BranchLabelMixin):
    """فئة شاملة لإنشاء تقارير المخزن"""

    def __init__(self, tenant, start_date=None, end_date=None, branch=None, central=False):
        self.tenant = tenant
        self.branch = branch
        # central: نطاق المخزن المركزي وحده (النمط الهجين، للإدارة فقط) بدل فرع.
        self.central = central
        self.start_date = start_date or (tz.localdate() - timedelta(days=30))
        self.end_date = end_date or tz.localdate()

    def _scoped(self, qs, field='stock__branch'):
        """فلترة نطاق التقرير: المخزن المركزي، أو فرع محدد، أو الكل."""
        if self.central:
            return qs.filter(**{field.replace('branch', 'is_central'): True})
        from apps.core.utils import filter_by_branch_strict
        return filter_by_branch_strict(qs, self.branch, field=field)

    @property
    def show_branch(self):
        return not self.central and super().show_branch

    def _scoped_stocks(self, qs):
        return qs.filter(is_central=True) if self.central else qs.for_branch(self.branch, strict=True)

    def get_summary_report(self):
        """تقرير ملخص المخزن - إجمالي الكميات والقيمة"""
        stock_quantities = self._scoped(StockQuantity.objects.filter(
            tenant=self.tenant
        ), 'stock__branch').select_related('item', 'stock')

        total_quantity = Decimal('0')
        total_reserved = Decimal('0')
        total_available = Decimal('0')
        low_stock_count = 0
        total_value = Decimal('0')
        unique_items = set()

        for sq in stock_quantities:
            unique_items.add(sq.item_id)
            total_quantity += sq.quantity or 0
            total_reserved += sq.reserved_quantity or 0
            total_available += sq.available_quantity or 0
            if sq.is_low_stock:
                low_stock_count += 1
            # حساب القيمة بناءً على سعر التكلفة
            if sq.item.cost_price:
                total_value += (sq.quantity or 0) * sq.item.cost_price

        return {
            'summary': {
                'total_quantity': float(total_quantity),
                'total_reserved': float(total_reserved),
                'total_available': float(total_available),
                'unique_items': len(unique_items),
                'low_stock_items': low_stock_count,
                'total_value': float(total_value),
            },
            'data': []
        }

    def get_by_item_report(self):
        """تقرير المخزن حسب المنتج"""
        items = Item.objects.filter(
            tenant=self.tenant
        ).prefetch_related('stock_quantities', 'item_units')

        data = []
        for item in items:
            stock_qty_list = self._scoped(item.stock_quantities.all(), 'stock__branch')
            
            total_qty = Decimal('0')
            total_reserved = Decimal('0')
            total_available = Decimal('0')
            low_stock = False

            for sq in stock_qty_list:
                total_qty += sq.quantity or 0
                total_reserved += sq.reserved_quantity or 0
                total_available += sq.available_quantity or 0
                if sq.is_low_stock:
                    low_stock = True

            data.append({
                'item_id': item.id,
                'item_name': item.name,
                'item_unit': item.base_unit_name or 'وحدة',
                'total_quantity': float(total_qty),
                'total_reserved': float(total_reserved),
                'total_available': float(total_available),
                'low_stock': low_stock,
                'cost_price': float(item.cost_price or 0),
                'total_value': float((total_qty or 0) * (item.cost_price or 0)),
                'storage_locations': len(stock_qty_list)
            })

        return {
            'data': sorted(data, key=lambda x: x['total_quantity'], reverse=True)
        }

    def get_by_category_report(self):
        """تقرير المخزن حسب الفئة"""
        from apps.items.models import Category

        categories = Category.objects.filter(
            tenant=self.tenant
        ).prefetch_related('items')

        data = []
        for category in categories:
            items_in_category = category.items.all()

            total_qty = Decimal('0')
            total_reserved = Decimal('0')
            total_available = Decimal('0')
            total_value = Decimal('0')
            item_count = 0
            low_stock_count = 0

            for item in items_in_category:
                item_count += 1
                stock_quantities = self._scoped(StockQuantity.objects.filter(
                    tenant=self.tenant,
                    item=item
                ), 'stock__branch')
                
                for sq in stock_quantities:
                    total_qty += sq.quantity or 0
                    total_reserved += sq.reserved_quantity or 0
                    total_available += sq.available_quantity or 0
                    if sq.is_low_stock:
                        low_stock_count += 1
                    total_value += (sq.quantity or 0) * (item.cost_price or 0)

            if item_count > 0:
                data.append({
                    'category_id': category.id,
                    'category_name': category.name,
                    'item_count': item_count,
                    'total_quantity': float(total_qty),
                    'total_reserved': float(total_reserved),
                    'total_available': float(total_available),
                    'low_stock_items': low_stock_count,
                    'total_value': float(total_value),
                })

        return {
            'data': sorted(data, key=lambda x: x['total_quantity'], reverse=True)
        }

    def get_by_stock_report(self, stock_id=None):
        """تقرير المخزن حسب الموقع (المخزن)
        إذا تم تحديد `stock_id`، نُرجع فقط بيانات ذلك المخزن (كم صف واحد في القائمة).
        """
        stocks_qs = Stock.objects.filter(
            tenant=self.tenant,
            is_active=True
        )
        stocks_qs = self._scoped_stocks(stocks_qs)

        if stock_id:
            stocks_qs = stocks_qs.filter(id=stock_id)

        stocks = stocks_qs.prefetch_related('quantities')

        data = []
        for stock in stocks:
            stock_qty_list = stock.quantities.all()
            
            total_qty = Decimal('0')
            total_reserved = Decimal('0')
            total_available = Decimal('0')
            total_value = Decimal('0')
            item_count = 0
            low_stock_count = 0

            for sq in stock_qty_list:
                if sq.quantity and sq.quantity > 0:
                    item_count += 1
                    total_qty += sq.quantity
                    total_reserved += sq.reserved_quantity or 0
                    total_available += sq.available_quantity or 0
                    total_value += sq.quantity * (sq.item.cost_price or 0)
                    if sq.is_low_stock:
                        low_stock_count += 1

            data.append({
                'stock_id': stock.id,
                'stock_name': self._party(stock),
                'item_count': item_count,
                'total_quantity': float(total_qty),
                'total_reserved': float(total_reserved),
                'total_available': float(total_available),
                'low_stock_items': low_stock_count,
                'total_value': float(total_value),
            })

        return {
            'data': sorted(data, key=lambda x: x['total_quantity'], reverse=True)
        }

    MOVEMENT_PAGE = 100

    def get_item_movement_report(self, item_id=None, stock_id=None, page=None):
        """
        حركة الأصناف خلال فترة زمنية. page=رقم يعيد صفحة واحدة من الأسطر (الإجماليات لكل الفترة دائماً)،
        وpage=None كل الأسطر (التصدير وPDF): آلاف الأسطر دفعة واحدة كانت تجمّد المتصفح (عميل 2027-01-02).
        """
        movements = self._scoped(StockMovement.objects.filter(
            tenant=self.tenant,
            movement_date__gte=self.start_date,
            movement_date__lte=self.end_date,
        ), 'stock__branch').select_related('item', 'stock').prefetch_related('item__item_units').order_by('-id')

        if item_id:
            movements = movements.filter(item_id=item_id)
        if stock_id:
            movements = movements.filter(stock_id=stock_id)

        import re as _re
        _ref_pattern = _re.compile(r'\b([A-Z]{2,6}-\d{3,7})\b')

        totals = movements.order_by().aggregate(
            count=Count('id'),
            total_in=Sum('quantity', filter=Q(direction='in')),
            total_out=Sum('quantity', filter=Q(direction='out')),
        )
        total_in, total_out = float(totals['total_in'] or 0), float(totals['total_out'] or 0)

        # رصيد أول المدة = الكمية الحالية ناقص كل ما تحرك منذ بدايتها، لكل المخازن المختارة معاً
        opening_qty = None
        if item_id:
            current = self._scoped(StockQuantity.objects.filter(tenant=self.tenant, item_id=item_id), 'stock__branch')
            since = self._scoped(StockMovement.objects.filter(
                tenant=self.tenant, item_id=item_id, movement_date__gte=self.start_date), 'stock__branch')
            if stock_id:
                current, since = current.filter(stock_id=stock_id), since.filter(stock_id=stock_id)
            moved = since.aggregate(i=Sum('quantity', filter=Q(direction='in')), o=Sum('quantity', filter=Q(direction='out')))
            opening_qty = float((current.aggregate(s=Sum('quantity'))['s'] or 0) - (moved['i'] or 0) + (moved['o'] or 0))

        pager = None
        if page is not None:
            pager = Paginator(movements, self.MOVEMENT_PAGE, orphans=10).get_page(page)
            movements = pager.object_list

        data = []
        for m in movements:
            qty_in = float(m.quantity) if m.direction == 'in' else 0
            qty_out = float(m.quantity) if m.direction == 'out' else 0
            data.append({
                'movement_date': m.movement_date,
                'item_name': m.item.name,
                'item_unit': m.item.base_unit_name,
                'stock_name': self._party(m.stock),
                'movement_type': m.get_movement_type_display(),
                'movement_type_key': m.movement_type,
                'direction': m.direction,
                'quantity_in': format_number(qty_in, 2) if qty_in else '—',
                'quantity_out': format_number(qty_out, 2) if qty_out else '—',
                'balance_after': format_number(float(m.balance_after), 2),
                'unit_cost': format_number(float(m.unit_cost), 2),
                'notes': m.notes,
                'source_ref': (_ref_pattern.search(m.notes or '').group(1) if _ref_pattern.search(m.notes or '') else ''),
                'is_reversal': m.is_reversal,
                'reversal_label': m.reversal_label,
            })

        # Build item/stock filter options
        items = Item.objects.filter(tenant=self.tenant).order_by('name')
        stocks = self._scoped_stocks(Stock.objects.filter(tenant=self.tenant)).order_by('name')

        return {
            'period': {'start': self.start_date, 'end': self.end_date},
            'summary': {
                'opening_qty': format_number(opening_qty, 2) if opening_qty is not None else None,
                'movement_count': format_number(totals['count'], 0),
                'total_in': format_number(total_in, 2),
                'total_out': format_number(total_out, 2),
                'net': format_number(total_in - total_out, 2),
                'closing_qty': format_number(opening_qty + total_in - total_out, 2) if opening_qty is not None else None,
            },
            'data': data,
            'pager': pager,
            'items': items,
            'stocks': stocks,
        }

    def get_low_stock_report(self):
        """تنبيهات المخزون المنخفض — المنتجات التي وصلت أو تجاوزت حد الحد الأدنى"""
        quantities = self._scoped(StockQuantity.objects.filter(
            tenant=self.tenant,
            stock__is_active=True,
        ).exclude(item__item_type='service'), 'stock__branch').select_related('item', 'stock').prefetch_related('item__item_units').order_by('item__name', 'stock__name')

        data = []
        for sq in quantities:
            if sq.is_low_stock:
                threshold = sq.min_quantity or sq.item.min_quantity or 0
                data.append({
                    'item_name': sq.item.name,
                    'item_unit': sq.item.base_unit_name,
                    'stock_name': self._party(sq.stock),
                    'quantity': format_number(float(sq.quantity), 2),
                    'available': format_number(float(sq.available_quantity), 2),
                    'reserved': format_number(float(sq.reserved_quantity), 2),
                    'min_quantity': format_number(float(threshold), 2),
                    'shortage': format_number(max(0, float(threshold) - float(sq.available_quantity)), 2),
                })

        return {
            'summary': {
                'low_stock_count': format_number(len(data), 0),
            },
            'data': data,
        }

    def get_controlled_substances_report(self):
        """سجل حركة الأصناف الخاضعة للرقابة / المخدرات خلال فترة زمنية — للصيدليات"""
        movements = self._scoped(StockMovement.objects.filter(
            tenant=self.tenant,
            item__is_controlled_substance=True,
            movement_date__gte=self.start_date,
            movement_date__lte=self.end_date,
        ), 'stock__branch').select_related('item', 'stock', 'created_by').order_by('-movement_date', '-id')

        data = []
        total_in = Decimal('0')
        total_out = Decimal('0')
        for m in movements:
            if m.direction == 'in':
                total_in += m.quantity
            else:
                total_out += m.quantity
            data.append({
                'movement_date': m.movement_date,
                'item_name': m.item.name,
                'generic_name': m.item.generic_name or '—',
                'item_unit': m.item.base_unit_name,
                'stock_name': self._party(m.stock),
                'movement_type': m.get_movement_type_display(),
                'direction': m.direction,
                'quantity': format_number(float(m.quantity), 2),
                'balance_after': format_number(float(m.balance_after), 2),
                'reference_type': m.reference_type or '—',
                'reference_id': m.reference_id or '—',
                'user': m.created_by.get_full_name() or m.created_by.username if m.created_by else '—',
                'notes': m.notes or '—',
            })

        return {
            'summary': {
                'total_in': format_number(float(total_in), 2),
                'total_out': format_number(float(total_out), 2),
                'movement_count': format_number(len(data), 0),
            },
            'data': data,
        }

    def _hard_currency_context(self):
        """سعر الصرف لعرض المبالغ بالعملة الصعبة — None لمن لا يعمل بوضع العملة الصعبة أو لم يسجّل سعراً."""
        tenant = self.tenant
        rate = Decimal(str(tenant.exchange_rate or 0))
        if not tenant.hard_currency_mode or rate <= 0:
            return None
        from apps.core.utils import currency_symbol
        updated_at = tenant.exchange_rate_updated_at
        updated_on = tz.localdate(updated_at) if updated_at else None
        today = tz.localdate()
        return {
            'rate': rate,
            'rate_display': format_number(rate, 2),
            'symbol': currency_symbol(tenant.hard_currency or 'USD'),
            'local_symbol': currency_symbol(tenant.currency or 'SDG'),
            'updated_on': updated_on,
            'is_today': bool(updated_on and updated_on >= today),
            'days_old': (today - updated_on).days if updated_on else None,
        }

    def get_valuation_report(self):
        """
        تقرير تقييم المخزون — قيمة كل صنف بسعر التكلفة وبسعر البيع والربح المتوقع، مجمّعة حسب الفئة.

        في وضع العملة الصعبة فقط يُضاف لكل مبلغ معادله (المفتاح نفسه مع _hc) مقسوماً على سعر الصرف
        المسجل، وهو السعر نفسه المعروض في الصفحة، فتتطابق الأرقام معه دائماً.
        """
        quantities = self._scoped(StockQuantity.objects.filter(
            tenant=self.tenant,
            quantity__gt=0,
        ), 'stock__branch').select_related('item', 'item__category', 'stock').prefetch_related('item__item_units')

        hc = self._hard_currency_context()
        zero = Decimal('0')
        money_keys = ('total_value', 'total_sale', 'total_profit')

        def display(raw):
            """نص كل مبلغ، ومعه معادله بالعملة الصعبة لمن يعمل بها."""
            out = {key: format_number(value, 2) for key, value in raw.items()}
            if hc:
                out.update({f'{key}_hc': format_number(value / hc['rate'], 2) for key, value in raw.items()})
            return out

        item_agg = {}
        for sq in quantities:
            entry = item_agg.setdefault(sq.item_id, {'item': sq.item, 'qty': zero})
            entry['qty'] += sq.quantity or zero

        rows = []
        grand_total_qty = zero
        no_cost_count = no_sale_count = 0
        for entry in item_agg.values():
            item, qty = entry['item'], entry['qty']
            cost, sale = item.cost_price or zero, item.selling_price or zero
            no_cost_count += not cost
            no_sale_count += not sale
            grand_total_qty += qty
            raw = {'total_value': qty * cost, 'total_sale': qty * sale, 'total_profit': qty * (sale - cost)}
            rows.append({
                'item_name': item.name,
                'item_unit': item.base_unit_name,
                'category_name': item.category.name if item.category else 'غير مصنف',
                'category_id': item.category_id,
                'total_qty': format_number(qty, 2),
                'raw': raw,
                **display({'cost_price': cost, 'selling_price': sale, **raw}),
            })

        rows.sort(key=lambda x: (x['category_name'], -x['raw']['total_value']))

        by_category = {}
        for row in rows:
            cat = by_category.setdefault(row['category_name'], {'items': [], 'raw': dict.fromkeys(money_keys, zero)})
            cat['items'].append(row)
            for key in money_keys:
                cat['raw'][key] += row['raw'][key]

        grand = {key: sum((cat['raw'][key] for cat in by_category.values()), zero) for key in money_keys}

        return {
            'hc': hc,
            'summary': {
                'item_count': format_number(len(item_agg), 0),
                'total_qty': format_number(grand_total_qty, 2),
                'category_count': format_number(len(by_category), 0),
                'no_cost_count': no_cost_count,
                'no_sale_count': no_sale_count,
                **display(grand),
            },
            'categories': [
                {'name': name, 'items': cat['items'], **display(cat['raw'])}
                for name, cat in sorted(by_category.items(), key=lambda x: -x[1]['raw']['total_value'])
            ],
        }

    def get_non_moving_report(self):
        """تقرير الأصناف الراكدة — لها مخزون لكن لا حركة خروج في الفترة"""
        from django.db.models import Max

        quantities = self._scoped(StockQuantity.objects.filter(
            tenant=self.tenant,
            quantity__gt=0,
        ), 'stock__branch').select_related('item', 'item__category', 'stock').prefetch_related('item__item_units')

        moving_item_ids = set(
            self._scoped(StockMovement.objects.filter(
                tenant=self.tenant,
                direction='out',
                movement_date__gte=self.start_date,
                movement_date__lte=self.end_date,
            ), 'stock__branch').values_list('item_id', flat=True)
        )

        item_agg = {}
        for sq in quantities:
            if sq.item_id in moving_item_ids:
                continue
            iid = sq.item_id
            if iid not in item_agg:
                item_agg[iid] = {
                    'item_name': sq.item.name,
                    'item_unit': sq.item.base_unit_name,
                    'category_name': sq.item.category.name if sq.item.category else 'غير مصنف',
                    'cost_price': float(sq.item.cost_price or 0),
                    'total_qty': Decimal('0'),
                }
            item_agg[iid]['total_qty'] += sq.quantity or Decimal('0')

        last_movement_qs = (
            self._scoped(StockMovement.objects.filter(tenant=self.tenant), 'stock__branch')
            .values('item_id')
            .annotate(last_date=Max('movement_date'))
        )
        last_movement = {m['item_id']: m['last_date'] for m in last_movement_qs}

        today = tz.localdate()
        data = []
        total_value = 0.0
        for iid, v in item_agg.items():
            qty = float(v['total_qty'])
            value = qty * v['cost_price']
            total_value += value
            last_date = last_movement.get(iid)
            days_idle = (today - last_date).days if last_date else None
            data.append({
                'item_name': v['item_name'],
                'item_unit': v['item_unit'],
                'category_name': v['category_name'],
                'total_qty': format_number(qty, 2),
                'cost_price': format_number(v['cost_price'], 2),
                'total_value': format_number(value, 2),
                'total_value_raw': value,
                'last_movement_date': last_date,
                'days_idle': days_idle,
            })

        data.sort(key=lambda x: -(x['days_idle'] or 99999))

        return {
            'period': {'start': self.start_date, 'end': self.end_date},
            'summary': {
                'non_moving_count': format_number(len(data), 0),
                'total_value': format_number(total_value, 2),
            },
            'data': data,
        }
