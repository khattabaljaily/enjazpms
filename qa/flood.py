"""Enjaz Comprehensive Test — 3.7: public forms that send e-mail, hammered by one visitor: password reset (20x for the same address)
and the registration request (10x). Counts the e-mails really written (EMAIL_BACKEND = files)."""
import glob, os, sys
from kt_common import ROOT, summary, verdict
from http_driver import Web
BASE = sys.argv[1]
MAIL = os.path.join(ROOT, 'mail')
mails = lambda: len(glob.glob(os.path.join(MAIL, '*.log')))
# الزائر من عنوان حقيقي كما يمرّره nginx في الإنتاج (X-Forwarded-For)؛ دونه يرى النظام 127.0.0.1 «عنواناً مشتركاً»
# فيوسّع الحد عشرة أضعاف حتى لا يُقفل الجميع (KT-04)
XFF = [('X-Forwarded-For', '203.0.113.7')]
w = Web(BASE, login_path='/accounts/login/'); w.op.addheaders = XFF; w.get('/accounts/password-reset/')
m0 = mails()
codes = [w.req('/accounts/password-reset/', {'email': 'a_cash@kt.test'}, follow=False)[0] for _ in range(20)]
sent = mails() - m0
verdict(sent <= 3, '3.7 20 password-reset requests for one address do not send 20 e-mails', f'e-mails written: {sent}, codes {sorted(set(codes))}')
w2 = Web(BASE, login_path='/accounts/login/'); w2.op.addheaders = XFF; w2.get('/accounts/login/')
m0 = mails()
codes = []
for i in range(10):
    c, t = w2.req('/accounts/api/register/request/', {'personal_email': f'v{i}@kt.test', 'business_name': f'شركة زائر {i}', 'phone': '0912345678',
                  'address': 'الخرطوم', 'version_type': 'single_store'}, follow=False)
    codes.append((c, t[:80]))
sent = mails() - m0
verdict(sent <= 3, '3.7 10 registration requests from one visitor do not send 10 e-mails', f'e-mails written: {sent}, first replies {codes[:2]}')
summary('flood')
