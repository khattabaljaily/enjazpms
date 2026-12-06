# سكربتات اختبار إنجاز الشامل (Enjaz Comprehensive Test)

المنهج: `/home/khattab/LocalServer/Enjaz-Comprehensive-Test/`. التقرير: `docs/ENJAZ-COMPREHENSIVE-TEST-2026-12-05.md`.
تعمل على نسخة معزولة وقاعدة MySQL تجريبية فقط، ولا تلمس قاعدة التطوير ولا الإنتاج. كلمات المرور فيها وهمية.
السكربتات نفسها في enjazpms وenjazims؛ يختلف الاختصار فقط (`pms` أو `ims`) ومنفذ الخادم.

```bash
# 0) نسخة مجمّدة من المستودع وإعدادات العزل (المثال لـ pms؛ لـ ims استبدل pms بـ ims)
git clone -q <المشروع> /tmp/pms_kt/src && cp secrets.json /tmp/pms_kt/src/ && ln -s <المشروع>/.env /tmp/pms_kt/src/.env
cp qa/kt_settings.py qa/kt_prod_settings.py /tmp/pms_kt/ && cp qa/coveragerc /tmp/pms_kt/.coveragerc
mkdir -p /tmp/kt_qa && cp qa/*.py qa/*.sh /tmp/kt_qa/
#   قاعدة kt_pms فارغة ثم: manage.py migrate --settings=kt_settings ثم collectstatic --settings=kt_settings
# 1) اختبارات المشروع كلها تحت قياس التغطية (قاعدة test_kt_pms)
/tmp/kt_qa/kt_runtests.sh pms
# 2) البيانات: مستأجران A وB وكل الأدوار
cd /tmp/pms_kt/src && PYTHONPATH=/tmp/pms_kt:/tmp/kt_qa .env/bin/python /tmp/kt_qa/s00_setup.py
# 3) الخادم الحي (DEBUG=False، تحت قياس التغطية): pms على 8766، ims على 8765
/tmp/kt_qa/kt_serve.sh pms 8766
# 4) التجارب
python3 /tmp/kt_qa/sec_live.py http://127.0.0.1:8766 /tmp/pms_kt/out/ids.json
PYTHONPATH=/tmp/pms_kt:/tmp/kt_qa .env/bin/python /tmp/kt_qa/ripple.py http://127.0.0.1:8766
PYTHONPATH=/tmp/pms_kt:/tmp/kt_qa .env/bin/python /tmp/kt_qa/fuzz_invoice.py http://127.0.0.1:8766
# كل سكربت في الجدول أدناه يُشغَّل بالطريقة نفسها
```

| الملف | الطبقة |
|---|---|
| `kt_settings.py` / `kt_prod_settings.py` | العزل (القاعدة والبريد والملفات والذكاء الاصطناعي)، ونسخة بقيم الإنتاج لـ`check --deploy` |
| `kt_runtests.sh` | اختبارات المشروع بأهداف `scripts/test.sh` نفسها تحت `coverage` |
| `kt_serve.sh` | الخادم الحي على القاعدة المعزولة تحت `coverage` |
| `s00_setup.py` | مستأجران، والمالك والكاشير ومستخدم بلا صلاحيات وموقوف، ومشرف المنصة ومساعدها |
| `sec_live.py` | 3.3 الدخول والجلسات والتخمين، 3.4 العزل، 3.5 XSS وCSRF وإعادة التوجيه |
| `ripple.py` | 1.2 دورة فاتورة آجلة ← دفعة ← دفعات خاطئة ← 6 دفعات متزامنة ← إلغاء، بفرق القاعدة كاملة |
| `fuzz_invoice.py` | 1.6 أرقام خاطئة في بنود الفاتورة ونقطة البيع |
| `cross_fields.py` | 3.4 معرّفات مستأجر آخر داخل حقول الفاتورة ونقطة البيع والدفعة |
| `xss_names.py` | 3.5 اسم صنف معادٍ في الصفحات التي يفتحها المالك (ينشئ صنفاً ومسودة فاتورة) |
| `min_price.py` | 1.6 أدنى سعر بيع بالطلب المباشر (سعر أقل، وخصم ينزل تحته) |
| `s01_objects.py` | كائن من كل نموذج يجلبه رابط بمعرّف، في A وB، وكل القدرات مفعّلة للمستأجرين (بعد `s00`) |
| `perm_matrix.py` | 3.4 كل رابط × 5 أدوار × GET/POST، والمتوقع من مفاتيح الرابط؛ ولقطة القاعدة قبل كل دور وبعده (1.2) |
| `route_models.py` / `cross_tenant.py` | 3.4 مالك B على كائنات A الحقيقية في كل رابط بمعرّف، GET وPOST، مع تجربة ضابطة |
| `ops.py` | 1.2/1.3/1.6 الشراء والدفع للمورد ومرتجع الشراء والبيع والمصروف والتحويل ودفعة العميل، بفرق القاعدة وأرقام محسوبة ومعادلات المطابقة بعد كل خطوة |
| `ops2.py` | 1.2/1.4/1.6 الجرد والإتلاف والسلفة والحافز والراتب (والراتب المكرر للشهر نفسه) |
| `conc.py` / `conc_returns.py` | 1.7 الطلب نفسه 6 مرات متزامنة: التحويل، ودفع الراتب، ودفعة المورد، والمرتجع |
| `csv_inject.py` | 3.5 صيغة في اسم عميل ثم التصدير |
| `uploads.py` | 3.6 ملفات معادية كصورة صنف (والمسار من الكتالوج في pms) مع تجربة ضابطة |
| `mock_ai.py` + `ai_abuse.py` | 1.10/3.7 خدمة ذكاء وهمية تعدّ الاستدعاءات (المنفذ 9099)، ثم الحد والطول وتعطل المزوّد. الخادمان بـ`start_servers.sh` |
| `flood.py` | 3.7 إغراق البريد: استعادة كلمة المرور وطلب التسجيل |
| `sessions.py` | 3.3 الجلسات المفتوحة بعد تغيير كلمة المرور والإيقاف والحذف وسحب الصلاحية |
| `backup_restore.py` | 3.11 نسخة المشترك ثم تغيير ثم استرجاع: بصمة كل جدول (**يحذف بيانات A اللاحقة، لا يُشغَّل أثناء مسح الواجهات**) |
| `volume.py` | 1.11 `build` مشترك C بسنة كاملة عبر خدمات النظام، ثم `measure` زمن كل صفحة وعدد استعلاماتها |
| `pw_*.py` / `hidden_tables.py` / `hidden_data.py` | 2.x فحوص المتصفح بـPlaywright (تُشغَّل بـ`python3` النظام لا بيئة المشروع): ظهور القوائم على الجوال، والأزرار العائمة، وعناوين الحقول، وحجب الشبكة الخارجية |
| `states.py` | 1.5 كل إجراء على فاتورة البيع في كل حالة، بالطلب المباشر |
| `kt_common.py` | دوال مشتركة (مستخدم HTTP مع JSON وCSRF) |

- لا تُشغَّل `manage.py test` مرتين في الوقت نفسه (قاعدة واحدة).
- `fuzz_invoice.py` يلغي ما يُنشأ من فواتير خاطئة بعد تسجيله.
