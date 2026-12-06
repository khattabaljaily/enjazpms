#!/bin/bash
set -u
for port in 8765 8766; do pid=$(ss -ltnp 2>/dev/null | grep ":$port " | grep -o "pid=[0-9]*" | cut -d= -f2); [ -n "$pid" ] && kill $pid; done; sleep 3
cd /home/khattab/LocalServer/enjaz/projects/enjazpms && .env/bin/python - <<'PY'
import json, MySQLdb
db = json.load(open('secrets.json'))['DATABASE']; db = db.get('default', db)
c = MySQLdb.connect(host=db.get('HOST') or 'localhost', user=db['USER'], passwd=db['PASSWORD'], port=int(db.get('PORT') or 3306)).cursor()
for n in ('kt_pms', 'kt_ims'):
    c.execute(f'DROP DATABASE IF EXISTS `{n}`'); c.execute(f'CREATE DATABASE `{n}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci')
PY
for s in pms ims; do d=/tmp/${s}_kt
  [ -d $d/out_r2 ] || mv $d/out $d/out_r2; mkdir -p $d/out
  git -C $d/src fetch -q origin kt-fixes-2026-12-05 && git -C $d/src checkout -q -f FETCH_HEAD
  rm -rf $d/media/*; cd $d/src
  PYTHONPATH=$d .env/bin/python manage.py migrate --settings=kt_settings --noinput > $d/out/migrate.log 2>&1
  PYTHONPATH=$d:/tmp/kt_qa .env/bin/python /tmp/kt_qa/s00_setup.py > $d/out/s00.log 2>&1
  PYTHONPATH=$d:/tmp/kt_qa .env/bin/python /tmp/kt_qa/s01_objects.py > $d/out/s01.log 2>&1
done
bash /tmp/kt_qa/start_servers.sh
for i in $(seq 1 60); do a=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8766/accounts/login/); b=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8765/accounts/login/); [ "$a$b" = "200200" ] && break; sleep 2; done
bash /tmp/kt_qa/kt_runtests.sh pms & bash /tmp/kt_qa/kt_runtests.sh ims &
/tmp/kt_tools/retest.sh pms 8766 & /tmp/kt_tools/retest.sh ims 8765 & wait
# خدمة الذكاء الوهمية مشتركة: كل مشروع وحده
for s in pms ims; do d=/tmp/${s}_kt; port=$([ $s = pms ] && echo 8766 || echo 8765); cd $d/src
  PYTHONPATH=$d .env/bin/python -c "import os;os.environ['DJANGO_SETTINGS_MODULE']='kt_settings';import django;django.setup();from apps.core.models import RateLimitHit;RateLimitHit.objects.all().delete()"
  PYTHONPATH=$d:/tmp/kt_qa timeout 1800 .env/bin/python /tmp/kt_qa/ai_abuse.py http://127.0.0.1:$port > $d/out/r2_ai_abuse.txt 2>&1; echo "EXIT $?" >> $d/out/r2_ai_abuse.txt; done
echo ALLDONE
