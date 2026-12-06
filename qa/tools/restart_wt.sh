#!/bin/bash
# يعيد تشغيل خادمي شجرة العمل (pms 8776، ims 8775) على القواعد المعزولة
for port in 8775 8776; do pid=$(ss -ltnp 2>/dev/null | grep ":$port " | grep -o "pid=[0-9]*" | cut -d= -f2); [ -n "$pid" ] && kill $pid; done
sleep 1
cd /home/khattab/LocalServer/enjaz/projects/enjazpms && PYTHONPATH=/tmp/pms_kt nohup .env/bin/python manage.py runserver 127.0.0.1:8776 --noreload --settings=kt_settings > /tmp/pms_kt/out/wt_server.log 2>&1 &
cd /home/khattab/LocalServer/enjaz/projects/enjazims && PYTHONPATH=/tmp/ims_kt nohup .env/bin/python manage.py runserver 127.0.0.1:8775 --noreload --settings=kt_settings > /tmp/ims_kt/out/wt_server.log 2>&1 &
for i in $(seq 1 40); do a=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8776/accounts/login/); b=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8775/accounts/login/); [ "$a$b" = "200200" ] && echo ready && exit 0; sleep 1; done; echo "not ready $a $b"
