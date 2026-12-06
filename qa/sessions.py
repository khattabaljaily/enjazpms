"""Enjaz Comprehensive Test — 3.3: what happens to OPEN sessions when the password changes, the user is suspended,
or a permission is removed. Uses a fresh user per case. Run like ops.py."""
import sys
from kt_common import IDS, PW, U, summary, verdict
from apps.accounts.models import PermissionGroup, User
BASE = sys.argv[1]; A = IDS['A']
def mk(name, keys=()):
    User.objects.filter(username=name).delete()
    u = User.objects.create_user(username=name, password=PW, tenant_id=A, email=f'{name}@kt.test', first_name=name)
    g, _ = PermissionGroup.objects.get_or_create(tenant_id=A, name=f'grp-{name}')
    g.set_permission_keys(list(keys)); g.save(); g.users.add(u)
    return u, g
def alive(s):
    c, _ = s.w.req('/', follow=False)
    return c == 200
# 1) password changed in another session
u, _ = mk('kt_s1')
s1, s2 = U(BASE, 'kt_s1'), U(BASE, 'kt_s1')
NEW = 'Kt-New-Pass-2026!y'
c, t = s2.w.req('/accounts/profile/', {'action': 'password', 'old_password': PW, 'new_password1': NEW, 'new_password2': NEW})
u.refresh_from_db()
verdict(u.check_password(NEW), 'control: password really changed', c)
verdict(not alive(s1), '3.3 password change ends the OTHER open sessions', f'old session still logged in: {alive(s1)}; changing session alive: {alive(s2)}')
# 2) user suspended while logged in
u, _ = mk('kt_s2')
s = U(BASE, 'kt_s2'); before = alive(s)
User.objects.filter(pk=u.pk).update(is_active=False)
verdict(before and not alive(s), '3.3 suspending a user ends their open session at the next request', f'before={before} after={alive(s)}')
# 3) permission removed while logged in
u, g = mk('kt_s3', ['view_customers'])
s = U(BASE, 'kt_s3')
c1, _ = s.w.req('/customers/', follow=False)
g.set_permission_keys([]); g.save()
c2, _ = s.w.req('/customers/', follow=False)
verdict(c1 == 200 and c2 != 200, '3.3 removing a permission takes effect at the next request', f'before {c1} after {c2} {s.w.location}')
# 4) user deleted while logged in
u, _ = mk('kt_s4')
s = U(BASE, 'kt_s4'); before = alive(s)
User.objects.filter(pk=u.pk).delete()
verdict(before and not alive(s), '3.3 deleting a user ends their session', f'before={before} after={alive(s)}')
summary('sessions')
