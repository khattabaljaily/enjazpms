#!/bin/bash
# full_suite.sh pms|ims LOG — كل أهداف scripts/test.sh على القاعدة المعزولة test_kt_* (PUBLIC_BASE_URL https)
s=$1; LOG=$2; cd /home/khattab/LocalServer/enjaz/projects/enjaz$s
TARGETS=()
for f in apps/core/test*.py; do m=$(basename "$f" .py); case "$m" in test_browser_surfaces|test_utils) continue ;; esac; TARGETS+=("apps.core.$m"); done
for d in apps/*/; do app=$(basename "$d"); [ "$app" = "core" ] && continue; ls "$d"test*.py >/dev/null 2>&1 || ls "$d"tests/__init__.py >/dev/null 2>&1 || continue; TARGETS+=("apps.$app"); done
PYTHONPATH=/tmp/${s}_kt ${KT_PY:-.env/bin/python} manage.py test "${TARGETS[@]}" --settings=kt_settings_pub --noinput --keepdb -v 1 > $LOG 2>&1
echo "EXIT $?" >> $LOG
