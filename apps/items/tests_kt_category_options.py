"""
KT-48 (مسح الواجهات، الجولة الثالثة): صفحة الأصناف تملأ قائمة التصنيفات من category_options_api، فمن يملك
view_items دون view_categories (الكاشير) كان يحصل على 403 وخطأ في الكونسول وقائمة تصنيفات فارغة. فشل قبل الإصلاح.
"""
from apps.accounts.models import PermissionGroup, User
from apps.core.test_utils import TenantTestCase
from apps.items.models import Category


class CategoryOptionsForItemViewersTests(TenantTestCase):
    def _login_with(self, perms, name):
        u = User.objects.create_user(username=f'u-{name}', password='secret123', tenant=self.tenant)
        PermissionGroup.objects.create(tenant=self.tenant, name=name, permissions={k: True for k in perms}).users.add(u)
        self.client.force_login(u)

    def setUp(self):
        super().setUp()
        Category.objects.create(tenant=self.tenant, name='مسكنات')

    def test_item_viewer_reads_category_names(self):
        self._login_with(['view_items'], 'كاشير')
        r = self.client.get('/items/categories/api/options/')
        self.assertEqual(r.status_code, 200)
        self.assertIn('مسكنات', [c['name'] for c in r.json()['categories']])

    def test_user_without_items_or_categories_is_still_refused(self):
        self._login_with(['view_dashboard'], 'بلا')
        r = self.client.get('/items/categories/api/options/')
        self.assertIn(r.status_code, (302, 403))
