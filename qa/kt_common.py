"""Shared helpers for the Enjaz Comprehensive Test scripts: Django on the isolated DB + a real HTTP user with JSON calls."""
import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.getcwd())
sys.path.insert(0, '/home/khattab/LocalServer/Enjaz-Comprehensive-Test/tools')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'kt_settings')
import django  # noqa: E402

django.setup()
from http_driver import Web  # noqa: E402

PW = 'Kt-Test-2026!x'
ROOT = os.path.dirname(os.getcwd())
IDS = json.load(open(os.path.join(ROOT, 'out', 'ids.json')))
results = []


def verdict(ok, what, ev=''):
    results.append((bool(ok), what, str(ev)))
    print(('PASS ' if ok else 'FAIL ') + what + ' :: ' + str(ev)[:300], flush=True)


def summary(name):
    out = os.path.join(ROOT, 'out', name + '.json')
    json.dump(results, open(out, 'w'), ensure_ascii=False, indent=1)
    print(json.dumps({'fail': sum(1 for r in results if not r[0]), 'pass': sum(1 for r in results if r[0])}))


class U:
    def __init__(self, base, name):
        self.base = base
        self.w = Web(base, login_path='/accounts/login/').login(name, PW)

    def js(self, path, body):
        req = urllib.request.Request(self.base + path, json.dumps(body).encode(), {
            'Content-Type': 'application/json', 'X-CSRFToken': self.w.cookie('csrftoken'),
            'Referer': self.base + '/', 'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json'})
        try:
            r = self.w.op.open(req, timeout=60)
        except urllib.error.HTTPError as e:
            r = e
        txt = r.read().decode('utf-8', 'replace')
        try:
            return r.getcode(), json.loads(txt)
        except ValueError:
            return r.getcode(), {'_raw': txt[:200]}
