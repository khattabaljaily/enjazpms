#!/usr/bin/env bash
# يُشغِّل كامل مجموعة الاختبارات (باستثناء اختبار المتصفح — انظر docs/TESTING.md).
# الاستخدام: scripts/test.sh [app_label ...]
#   scripts/test.sh                  → كل التطبيقات
#   scripts/test.sh apps.sales       → تطبيق واحد فقط
#   KEEPDB=0 scripts/test.sh         → إعادة إنشاء قاعدة الاختبار من الصفر
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

KEEPDB_FLAG="--keepdb"
if [ "${KEEPDB:-1}" = "0" ]; then
  KEEPDB_FLAG=""
fi

# الأهداف تُكتشف تلقائياً (اختبار خطاب 2026-12-05: القائمة المكتوبة يدوياً كانت تُسقط تطبيقات كاملة —
# store وai وcirculars وportal وsync… — ووحدات في apps.core مثل tests_billing، فلا تُشغَّل اختباراتها):
#   - apps.core بوحداته، ما عدا apps/core/test_browser_surfaces.py (يحتاج Playwright مُثبَّتاً يدوياً وغير مُدرَج في
#     requirements.txt عمداً — شغِّله منفصلاً، راجع docs/TESTING.md) وtest_utils (أدوات لا اختبارات).
#   - كل تطبيق آخر فيه ملف test*.py.
TARGETS=()
for f in apps/core/test*.py; do
  m=$(basename "$f" .py)
  case "$m" in test_browser_surfaces|test_utils) continue ;; esac
  TARGETS+=("apps.core.$m")
done
for d in apps/*/; do
  app=$(basename "$d")
  [ "$app" = "core" ] && continue
  ls "$d"test*.py >/dev/null 2>&1 || ls "$d"tests/__init__.py >/dev/null 2>&1 || continue
  TARGETS+=("apps.$app")
done
if [ "$#" -gt 0 ]; then
  TARGETS=("$@")
fi

source .env/bin/activate 2>/dev/null || true
python manage.py test "${TARGETS[@]}" $KEEPDB_FLAG -v 1
