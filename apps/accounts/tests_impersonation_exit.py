"""الخروج من «دخول كمدير المشترك» يعيد المشرف العام إلى حسابه مهما كانت حالة المشترك."""
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.core.middleware import MaintenanceModeMiddleware
from apps.core.models import Tenant
from apps.core.test_utils import TenantTestCase

PLAIN_STATIC = {**settings.STORAGES,
                'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}}


@override_settings(STORAGES=PLAIN_STATIC)
class ImpersonationExitTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.root = User.objects.create_superuser(username='root-exit', password='rootpass1')
        self.client.force_login(self.root)

    def _enter(self, **state):
        Tenant.objects.filter(pk=self.tenant.pk).update(**state)
        r = self.client.post(reverse('accounts:login_as_tenant_api', args=[self.tenant.pk]), {'password': 'rootpass1'})
        self.assertEqual(r.status_code, 200, r.content.decode())
        self.assertEqual(int(self.client.session['_auth_user_id']), self.user.pk)

    def _assert_exit(self):
        r = self.client.get(reverse('accounts:exit_impersonation'))
        self.assertRedirects(r, reverse('core:admin_dashboard'), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session['_auth_user_id']), self.root.pk)
        self.assertNotIn('_impersonator_id', self.client.session)

    def test_active(self):
        self._enter()
        self._assert_exit()

    def test_expired_subscription(self):
        self._enter(subscription_expires=timezone.localdate() - timedelta(days=5))
        page = self.client.get(reverse('core:dashboard'), follow=True)
        self.assertContains(page, reverse('accounts:exit_impersonation'))
        self._assert_exit()

    def test_suspended(self):
        self._enter(is_active=False)
        self._assert_exit()

    def test_pending_approval(self):
        self._enter(is_approved=False)
        page = self.client.get(reverse('core:dashboard'), follow=True)
        self.assertContains(page, reverse('accounts:exit_impersonation'))
        self._assert_exit()

    def test_terms_not_accepted(self):
        self._enter(terms_version='', terms_accepted_at=None)
        page = self.client.get(reverse('core:dashboard'), follow=True)
        self.assertContains(page, reverse('accounts:exit_impersonation'))
        self._assert_exit()

    def test_maintenance(self):
        self._enter()
        with mock.patch.object(MaintenanceModeMiddleware, '_is_maintenance', return_value={'maintenance_mode': True}):
            self._assert_exit()

    def test_expired_tenant_admin_gains_nothing_from_the_open_path(self):
        Tenant.objects.filter(pk=self.tenant.pk).update(subscription_expires=timezone.localdate() - timedelta(days=5))
        self.client.force_login(self.user)
        r = self.client.get(reverse('accounts:exit_impersonation'))
        self.assertRedirects(r, reverse('core:dashboard'), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session['_auth_user_id']), self.user.pk)
        self.assertRedirects(self.client.get(reverse('core:dashboard')), '/subscription/', fetch_redirect_response=False)
