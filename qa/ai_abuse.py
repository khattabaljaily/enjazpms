"""Enjaz Comprehensive Test — 1.10/3.7: the AI assistant against a fake DeepSeek (mock_ai.py). Success, then cost: how many paid calls can
one user make in a row? Also a 200 KB message and a long history (token cost)."""
import json, sys, urllib.request
from kt_common import U, summary, verdict
BASE = sys.argv[1]
cnt = lambda: json.loads(urllib.request.urlopen('http://127.0.0.1:9099/count').read())['calls']
own = U(BASE, 'a_owner')
c, j = own.js('/ai/chat/', {'message': 'ما مبيعات اليوم؟'})
verdict(c == 200, '1.10 AI chat answers through the (fake) provider', f'{c} {str(j)[:120]}')
n0 = cnt()
codes = [own.js('/ai/chat/', {'message': f'سؤال رقم {i}'})[0] for i in range(40)]
made = cnt() - n0
verdict(made <= 20, '3.7 one user cannot make unlimited paid AI calls (40 in a row)', f'provider calls {made}/40 codes {sorted(set(codes))}')
n0 = cnt()
c, j = own.js('/ai/chat/', {'message': 'س' * 200000})
verdict(c in (400, 413) or cnt() == n0, '3.7 a 200 KB message is refused before reaching the provider', f'{c} provider calls +{cnt() - n0}')
n0 = cnt()
c, j = own.js('/ai/chat/', {'message': 'x', 'history': [{'role': 'user', 'content': 'y' * 5000}] * 200})
verdict(c in (400, 413) or cnt() == n0, '3.7 a 1 MB history is refused or trimmed', f'{c} provider calls +{cnt() - n0} {str(j)[:80]}')
summary('ai_abuse')
