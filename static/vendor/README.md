# مكتبات الواجهة محلياً (اختبار خطاب KT-33/KT-35)
كانت تُحمَّل من cdn.jsdelivr.net وcode.jquery.com وcdn.datatables.net وcdnjs.cloudflare.com وGoogle Fonts،
فينكسر النظام كله إن غاب الإنترنت أو حُجبت تلك النطاقات. الإصدارات نفسها، من سجل npm، وتحققتُ من بصمة كل حزمة
(sha512 من `dist.integrity`) قبل النسخ:

| المكتبة | الإصدار | الحزمة |
|---|---|---|
| Bootstrap (RTL) | 5.3.0 | bootstrap |
| jQuery | 3.7.1 | jquery |
| DataTables + Bootstrap 5 | 1.13.6 | datatables.net, datatables.net-bs5 |
| Chart.js | 4.4.0 | chart.js (`dist/chart.umd.js`، مصغّر أصلاً) |
| Font Awesome Free | 6.4.0 | @fortawesome/fontawesome-free |
| Cairo | ملفات المشروع `static/fonts/cairo` | — |
