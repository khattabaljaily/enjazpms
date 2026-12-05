#!/usr/bin/env bash
# usage: kt_runtests.sh pms|ims — project's own test.sh targets, isolated settings, under coverage
s=$1; d=/tmp/${s}_kt; cd $d/src
CS=$(ls -d /tmp/kt-cov/lib/python3*/site-packages)
# الأهداف بالاكتشاف نفسه الذي يستعمله scripts/test.sh (كل وحدات apps.core عدا اختبار المتصفح، وكل تطبيق فيه اختبارات)
T=""
for f in apps/core/test*.py; do m=$(basename "$f" .py); case "$m" in test_browser_surfaces|test_utils) continue ;; esac; T="$T apps.core.$m"; done
for dd in apps/*/; do app=$(basename "$dd"); [ "$app" = "core" ] && continue; ls "$dd"test*.py >/dev/null 2>&1 || continue; T="$T apps.$app"; done
PYTHONPATH=$d:$CS COVERAGE_RCFILE=$d/.coveragerc timeout 4h .env/bin/python -m coverage run manage.py test $T --settings=kt_settings --noinput -v 1 > $d/out/tests.log 2>&1
echo "EXIT $?" >> $d/out/tests.log
