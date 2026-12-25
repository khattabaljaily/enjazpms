"""
حذف مشترك من لوحة المشرف العام: ينجح لنسخة المؤسسات بكل مستنداتها (طلبات الشراء والشحنات وتحويلات الفروع)،
وإن فشل فلا يتغير شيء، ولا تصل رسالة تقنية إلى المستخدم.
"""
import inspect
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.apps import apps as django_apps
from django.conf import settings
from django.db.models import PROTECT, RESTRICT, ProtectedError
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.branch_transfers.models import BranchTransfer
from apps.core import views
from apps.core.errors import public_error
from apps.core.models import Branch, SubscriptionInvoice, SubscriptionPayment, Tenant
from apps.core.test_utils import TenantTestCase, make_customer, make_item, make_stock, make_treasury
from apps.expenses.models import Expense, ExpenseCategory
from apps.items.models import Item
from apps.requisitions.models import PurchaseRequisition, PurchaseRequisitionLine
from apps.stocks.models import Shipment, ShipmentLine, Stock


class TenantDeletionTests(TenantTestCase):
    version_type = 'multi_branch'
    subscription_plan = 'enterprise'

    def setUp(self):
        super().setUp()
        self.root = User.objects.create_superuser(username='root-del', password='rootpass1')
        self.client.force_login(self.root)
        self.other = Tenant.objects.create(
            name='مشترك آخر', business_type=self.tenant.business_type, subscription_plan='enterprise',
            version_type='multi_branch', terms_version=settings.TERMS_VERSION, terms_accepted_at=timezone.now())
        self._fill(self.tenant)
        self._fill(self.other)

    def _fill(self, tenant):
        today = timezone.localdate()
        branch = Branch.objects.create(tenant=tenant, name='فرع الشمال')
        stock = make_stock(tenant, name='مخزن الشمال', branch=branch)
        central = Stock.objects.create(tenant=tenant, name='المخزن المركزي', is_central=True)
        item = make_item(tenant, name='صنف أ')
        make_customer(tenant, branch=branch)
        src = make_treasury(tenant, name='خزينة المصدر')
        dst = make_treasury(tenant, name='خزينة الوجهة', branch=branch)
        req = PurchaseRequisition.objects.create(tenant=tenant, branch=branch, stock=stock, request_date=today)
        req_line = PurchaseRequisitionLine.objects.create(
            tenant=tenant, requisition=req, item=item, requested_quantity=Decimal('3'))
        shipment = Shipment.objects.create(
            tenant=tenant, branch=branch, from_stock=central, to_stock=stock, shipment_date=today, requisition=req)
        ShipmentLine.objects.create(
            tenant=tenant, shipment=shipment, item=item, quantity_sent=Decimal('3'), requisition_line=req_line)
        BranchTransfer.objects.create(
            tenant=tenant, direction='to_branch', branch=branch, transfer_date=today, amount=Decimal('10'),
            from_treasury=src, to_treasury=dst)
        Expense.objects.create(
            tenant=tenant, category=ExpenseCategory.objects.create(tenant=tenant, name='تشغيل'), description='مصروف',
            amount=Decimal('5'), expense_date=today, payment_method=Expense.PAYMENT_CASH, treasury=src)

    def _delete(self):
        return self.client.post(reverse('core:tenant_delete_api', args=[self.tenant.pk]))

    def _counts(self, tenant):
        return {m._meta.label: m._base_manager.filter(tenant=tenant).count() for m in django_apps.get_models()
                if any(f.name == 'tenant' for f in m._meta.fields)}

    def test_enterprise_tenant_is_deleted_and_other_is_untouched(self):
        other_before, pk = self._counts(self.other), self.tenant.pk
        r = self._delete()
        self.assertEqual(r.status_code, 200, r.content.decode())
        self.assertFalse(Tenant.objects.filter(pk=pk).exists())
        left = {}
        for m in django_apps.get_models():
            if any(f.name == 'tenant' for f in m._meta.fields):
                n = m._base_manager.filter(tenant_id=pk).count()
                if n:
                    left[m._meta.label] = n
        self.assertEqual(left, {})
        self.assertEqual(self._counts(self.other), other_before)

    def test_failure_changes_nothing(self):
        before = self._counts(self.tenant)
        with mock.patch.object(Tenant, 'delete', side_effect=RuntimeError('boom')):
            r = self._delete()
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self._counts(self.tenant), before)

    def test_tenant_with_subscription_records_is_refused_with_a_clear_message(self):
        today = timezone.localdate()
        for make in (
            lambda: SubscriptionPayment.objects.create(
                tenant=self.tenant, receipt_number='ENJ-TEST-1', amount=Decimal('20'), plan='enterprise',
                period_days=30, period_start=today, period_end=today + timedelta(days=30)),
            lambda: SubscriptionInvoice.objects.create(
                tenant=self.tenant, invoice_number='INV-TEST-1', amount=Decimal('20'), plan='enterprise',
                period_days=30, due_date=today),
        ):
            record = make()
            before = self._counts(self.tenant)
            r = self._delete()
            self.assertEqual(r.status_code, 400)
            self.assertIn('سجلات اشتراك', r.json()['message'])
            self.assertEqual(self._counts(self.tenant), before)
            record.delete()

    def test_every_protecting_model_is_handled(self):
        """موديل جديد فيه PROTECT ولم يُضف إلى حذف المشترك يُفشل هذا الاختبار."""
        source = inspect.getsource(views._delete_tenant_data)
        kept = {'SubscriptionPayment', 'SubscriptionInvoice'}   # سجلات مالية للمنصة: تمنع الحذف عمداً
        by_cascade = {'BOMLine'}                                # تُحذف مع BOMRecipe
        missing = [
            m._meta.label for m in django_apps.get_models()
            if any(f.name == 'tenant' for f in m._meta.fields)
            and any(f.remote_field and f.remote_field.on_delete in (PROTECT, RESTRICT) for f in m._meta.fields)
            and m.__name__ not in kept | by_cascade
            and f'{m.__name__}.objects.filter(**t).delete()' not in source
        ]
        self.assertEqual(missing, [], 'موديلات تمنع حذف المشترك ولم تُضف إلى _delete_tenant_data')

    def test_protected_error_is_not_shown_to_the_user(self):
        item = Item.objects.filter(tenant=self.tenant).first()
        with self.assertRaises(ProtectedError) as ctx:
            item.delete()
        self.assertEqual(public_error(ctx.exception, 'بديل'), 'بديل')
