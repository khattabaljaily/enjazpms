"""
اختبار خطاب 2026-12-05 — الحد من الإساءة (KT-04، KT-09، المساعد الذكي).

أُعيدت كلها حية: 30 كلمة مرور خاطئة ثم الصحيحة تدخل في كل باب (الدخول، وواجهة الدخول، ولوحة الإدارة)،
و20 طلب استعادة = 20 رسالة، و10 طلبات تسجيل = 10 رسائل، و40 سؤالاً للمساعد وصلت كلها للمزوّد.
"""
import json
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.core import ratelimit
from apps.core.models import RateLimitHit
from apps.core.test_utils import TenantTestCase

PW = 'Correct-Horse-9!'


class LoginThrottleTests(TenantTestCase):
    subscription_plan = 'pro'

    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_user(username='Throttle-Owner', password=PW, tenant=self.tenant,
                                              email='owner@kt.test', is_tenant_admin=True)
        self.client = Client()  # بلا جلسة

    def attempt(self, password, ip='10.0.0.1', username='throttle-owner', url='accounts:login', **extra):
        return self.client.post(reverse(url), {'username': username, 'password': password},
                                REMOTE_ADDR=ip, **extra)

    def test_sixth_wrong_attempt_blocks_even_the_right_password(self):
        for _ in range(5):
            self.assertEqual(self.attempt('wrong').status_code, 200)
        resp = self.attempt(PW)
        self.assertEqual(resp.status_code, 429)
        self.assertContains(resp, 'محاولات الدخول', status_code=429)
        self.assertIn('Retry-After', resp)

    def test_stranger_does_not_lock_the_owner_out_from_another_address(self):
        for _ in range(6):
            self.attempt('guess', ip='66.66.66.66')
        resp = self.attempt(PW, ip='10.0.0.9')
        self.assertEqual(resp.status_code, 302, 'المالك يدخل من عنوانه رغم تخمين الغريب')

    def test_block_expires_by_itself(self):
        for _ in range(5):
            self.attempt('wrong')
        self.assertEqual(self.attempt(PW).status_code, 429)
        RateLimitHit.objects.update(created_at=timezone.now() - timedelta(minutes=16))
        self.assertEqual(self.attempt(PW).status_code, 302, 'بعد المدة يدخل المالك الحقيقي')

    def test_success_resets_the_counter(self):
        for _ in range(4):
            self.attempt('wrong')
        self.assertEqual(self.attempt(PW).status_code, 302)
        self.client.logout()
        for _ in range(4):
            self.assertEqual(self.attempt('wrong').status_code, 200)

    def test_case_and_unicode_variants_count_together(self):
        for name in ('THROTTLE-OWNER', 'Throttle-Owner', ' throttle-owner ', 'throttle-owner', 'ＴＨＲＯＴＴＬＥ-owner'):
            self.attempt('wrong', username=name)
        self.assertEqual(self.attempt(PW, username='Throttle-OWNER').status_code, 429)

    def test_forged_forwarded_for_header_does_not_evade_the_limit(self):
        # nginx يضيف عنوان العميل الحقيقي آخراً؛ ما قبله يكتبه المهاجم ويغيّره كل مرة
        for i in range(5):
            self.attempt('wrong', ip='127.0.0.1', HTTP_X_FORWARDED_FOR=f'1.1.1.{i}, 9.9.9.9')
        resp = self.attempt(PW, ip='127.0.0.1', HTTP_X_FORWARDED_FOR='2.2.2.2, 9.9.9.9')
        self.assertEqual(resp.status_code, 429)

    def test_json_login_api_and_admin_login_are_limited_too(self):
        for _ in range(5):
            self.client.post(reverse('accounts:login_api'), {'username': 'throttle-owner', 'password': 'x'},
                             REMOTE_ADDR='10.1.1.1')
        resp = self.client.post(reverse('accounts:login_api'), {'username': 'throttle-owner', 'password': PW},
                                REMOTE_ADDR='10.1.1.1')
        self.assertEqual(resp.status_code, 429)
        self.assertFalse(resp.json()['success'])
        for _ in range(5):
            self.client.post(reverse('admin:login'), {'username': 'kt-root', 'password': 'x'}, REMOTE_ADDR='10.2.2.2')
        self.assertEqual(self.client.post(reverse('admin:login'), {'username': 'kt-root', 'password': 'x'},
                                          REMOTE_ADDR='10.2.2.2').status_code, 429)

    def test_unknown_client_address_does_not_lock_everyone_out(self):
        # gunicorn على unix socket (REMOTE_ADDR فارغ) أو خلف nginx بلا X-Forwarded-For: كل الزوار «عنوان» واحد.
        # 30 محاولة خاطئة من غرباء على حسابات مختلفة يجب ألا تمنع المالك من الدخول.
        for i in range(30):
            self.attempt('wrong', ip='', username=f'stranger-{i}')
        self.assertEqual(self.attempt(PW, ip='').status_code, 302)
        for i in range(30):
            self.attempt('wrong', ip='127.0.0.1', username=f'other-{i}')
        self.assertEqual(self.attempt(PW, ip='127.0.0.1').status_code, 302)

    def test_logged_in_user_cannot_reset_someone_elses_counter(self):
        # المراجع الثاني (B7): مستخدم داخل النظام يرسل اسم الضحية إلى صفحة الدخول فيُصفَّر عدّادها
        for _ in range(4):
            self.attempt('wrong')
        other = User.objects.create_user(username='kt-attacker', password='Attack-Pass-9!', tenant=self.tenant)
        self.client.force_login(other)
        self.attempt('anything')            # مصادَق عليه، والاسم المرسَل للضحية
        self.client.logout()
        self.attempt('wrong')               # الخامسة: لو صُفِّر العدّاد لكانت الأولى
        self.assertEqual(self.attempt(PW).status_code, 429, 'العدّاد لم يُصفَّر')

    def test_agent_portal_session_is_twelve_hours(self):
        import pathlib
        from django.conf import settings
        src = (pathlib.Path(settings.BASE_DIR) / 'apps/agents/views.py').read_text(encoding='utf-8')
        self.assertNotIn('60 * 60 * 24 * 30', src)
        self.assertIn('set_expiry(settings.SESSION_COOKIE_AGE)', src)

    def test_ipv6_addresses_of_one_network_share_a_counter(self):
        rf = RequestFactory()
        a = ratelimit.client_ip(rf.get('/', REMOTE_ADDR='2001:db8:1:2::1'))
        b = ratelimit.client_ip(rf.get('/', REMOTE_ADDR='2001:db8:1:2:ffff::9'))
        self.assertEqual(a, b)


class MailAndAssistantLimitTests(TenantTestCase):
    subscription_plan = 'pro'

    def test_password_reset_reply_is_identical_for_known_and_unknown_and_limited(self):
        User.objects.create_user(username='known', password=PW, tenant=self.tenant, email='known@kt.test')
        anon = Client()
        replies = []
        for email in ('nobody@kt.test', 'known@kt.test'):
            resp = anon.post(reverse('accounts:password_reset_request'), {'email': email}, follow=True,
                             REMOTE_ADDR='10.3.3.3')
            replies.append([str(m) for m in resp.context['messages']])
        self.assertEqual(replies[0], replies[1], 'الرد يتطابق للمسجّل وغير المسجّل')
        self.assertEqual(len(mail.outbox), 1, 'يُرسل بريد واحد فقط، للمسجّل')

    def test_twenty_reset_requests_send_at_most_three_mails(self):
        User.objects.create_user(username='known2', password=PW, tenant=self.tenant, email='known2@kt.test')
        anon = Client()
        for _ in range(20):
            anon.post(reverse('accounts:password_reset_request'), {'email': 'known2@kt.test'}, REMOTE_ADDR='10.4.4.4')
        self.assertLessEqual(len(mail.outbox), 3)

    def test_registration_requests_are_limited_per_address(self):
        anon = Client()
        data = {'personal_email': 'v@kt.test', 'business_name': 'شركة', 'phone': '0912345678', 'address': 'الخرطوم',
                'version_type': 'single_store'}
        codes = [anon.post(reverse('accounts:registration_request_api'), data, REMOTE_ADDR='10.5.5.5').status_code
                 for _ in range(6)]
        self.assertIn(429, codes)
        self.assertLessEqual(len(mail.outbox), 3)

    def test_assistant_limit_and_length_caps(self):
        url = reverse('ai:chat')
        with mock.patch('apps.ai.views.chat', return_value='رد') as chat:
            ok = self.client.post(url, json.dumps({'message': 'مرحبا'}), content_type='application/json')
            self.assertEqual(ok.status_code, 200)
            long = self.client.post(url, json.dumps({'message': 'س' * 5000}), content_type='application/json')
            self.assertEqual(long.status_code, 400)
            self.assertEqual(chat.call_count, 1, 'الرسالة الطويلة لا تصل إلى المزوّد')
            codes = [self.client.post(url, json.dumps({'message': f'سؤال {i}'}), content_type='application/json').status_code
                     for i in range(40)]
            self.assertIn(429, codes)
            self.assertLessEqual(chat.call_count, 31, 'لا يصل المزوّد أكثر من الحد')
            sent = chat.call_args[0][1]
            self.assertIsInstance(sent, list)

    def test_history_turns_are_trimmed(self):
        url = reverse('ai:chat')
        with mock.patch('apps.ai.views.chat', return_value='رد') as chat:
            self.client.post(url, json.dumps({'message': 'x', 'history': [{'role': 'user', 'content': 'y' * 9000}] * 30}),
                             content_type='application/json')
            history = chat.call_args[0][1]
            self.assertLessEqual(len(history), 10)
            self.assertTrue(all(len(t['content']) <= 2000 for t in history))
