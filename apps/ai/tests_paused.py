"""إيقاف خدمات الذكاء الاصطناعي لمشترك واحد: لا يصل أي طلب للمزوّد، وبقية الباقة لا تتأثر، والعودة فورية."""
import json
from unittest import mock

from django.test import override_settings
from django.urls import reverse

from apps.ai import services
from apps.core.models import AI_PAUSED_MESSAGE, current_ai_paused
from apps.core.test_utils import TenantTestCase


@override_settings(DEEPSEEK_API_KEY='k')
class AiPausedTests(TenantTestCase):
    subscription_plan = 'pro'

    def setUp(self):
        super().setUp()
        self.pause(True)

    def pause(self, value):
        self.tenant.ai_paused = value
        self.tenant.save(update_fields=['ai_paused'])

    def ask(self):
        return self.client.post(reverse('ai:chat'), data=json.dumps({'message': 'مرحبا'}),
                                content_type='application/json')

    def test_every_ai_endpoint_refuses_without_calling_the_provider(self):
        with mock.patch('apps.ai.services.requests.post') as post:
            for resp in (self.ask(), self.client.get(reverse('ai:insights')), self.client.get(reverse('ai:advices'))):
                self.assertEqual(resp.status_code, 403)
                self.assertEqual(resp.json(), {'error': AI_PAUSED_MESSAGE, 'code': 'ai_paused'})
        post.assert_not_called()

    def test_message_is_the_same_for_everyone_and_gives_no_reason(self):
        for admin in (True, False):
            self.user.is_tenant_admin = admin
            self.user.save(update_fields=['is_tenant_admin'])
            html = self.client.get(reverse('core:dashboard')).content.decode()
            self.assertEqual(AI_PAUSED_MESSAGE in html, admin or 'ai-adv-wrapper' in html)
        self.assertEqual(AI_PAUSED_MESSAGE, 'لا يمكنك استخدام الذكاء الاصطناعي في الوقت الحالي. للاستفسار يرجى التواصل مع الدعم الفني.')
        self.assertNotIn('سداد', AI_PAUSED_MESSAGE)

    def test_service_layer_is_closed_for_callers_without_their_own_check(self):
        token = current_ai_paused.set(True)
        try:
            with mock.patch('apps.ai.services.requests.post') as post:
                self.assertEqual(services.smart_map_headers(['a'], [{'key': 'name', 'label': 'الاسم'}]), {})
                self.assertIsNone(services._ask_json('s', 'p'))
                self.assertEqual(services._post_deepseek({})[1], services.AI_PAUSED_MESSAGE)
                self.assertEqual(services._call_deepseek([]), services.AI_PAUSED_MESSAGE)
            post.assert_not_called()
        finally:
            current_ai_paused.reset(token)

    def test_rest_of_the_plan_stays_and_flag_does_not_leak_after_the_request(self):
        self.assertEqual(self.client.get(reverse('core:dashboard')).status_code, 200)
        self.assertTrue(self.tenant.plan_allows('store') and self.tenant.plan_allows('agents'))
        self.assertFalse(current_ai_paused.get())

    def test_dashboard_explains_instead_of_loading_tips(self):
        html = self.client.get(reverse('core:dashboard')).content.decode()
        self.assertIn(AI_PAUSED_MESSAGE, html)
        self.assertNotIn('js/ai_advices.js', html)

    def test_resuming_restores_the_service_at_once(self):
        self.pause(False)
        with mock.patch('apps.ai.views.chat', return_value='أهلاً'):
            self.assertEqual(self.ask().json()['reply'], 'أهلاً')

    def test_platform_admin_toggles_it_from_the_tenant_form(self):
        from django.forms.models import model_to_dict
        from apps.core.forms import TenantForm
        data = {k: v for k, v in model_to_dict(self.tenant, fields=TenantForm.Meta.fields).items() if v is not None}
        data.pop('ai_paused')
        form = TenantForm(data, instance=self.tenant)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertFalse(form.save().ai_paused)
        form = TenantForm({**data, 'ai_paused': 'on'}, instance=self.tenant)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertTrue(form.save().ai_paused)

    def test_subscriptions_screen_button_sets_the_requested_state(self):
        from apps.accounts.models import User
        url = reverse('core:tenant_ai_pause_api', args=[self.tenant.pk])
        self.assertEqual(self.client.post(url, {'paused': '0'}).status_code, 403)   # مدير المشترك لا يرفع الإيقاف عن نفسه
        self.client.force_login(User.objects.create_superuser(username='su', email='su@x.test', password='x'))
        for value, expected in (('0', False), ('0', False), ('1', True), ('1', True)):
            self.assertEqual(self.client.post(url, {'paused': value}).json()['ai_paused'], expected)
            self.tenant.refresh_from_db()
            self.assertIs(self.tenant.ai_paused, expected)
        self.assertEqual(self.client.post(url, {}).status_code, 400)
        self.assertEqual(self.client.get(url).status_code, 405)
