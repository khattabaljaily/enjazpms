#!/bin/bash
# retest.sh pms|ims PORT — الجولة الثانية: كل سكربتات qa بالترتيب على الخادم المعزول، ومخرج كل سكربت في out/r2_<name>.txt
s=$1; PORT=$2; d=/tmp/${s}_kt; B=http://127.0.0.1:$PORT; O=$d/out; cd $d/src
reset_limits() { PYTHONPATH=$d .env/bin/python -c "import os;os.environ['DJANGO_SETTINGS_MODULE']='kt_settings';import django;django.setup();from apps.core.models import RateLimitHit;RateLimitHit.objects.all().delete()" >/dev/null 2>&1; }
dj() { reset_limits; local n=$1; shift; echo "[$(date +%H:%M:%S)] $n" >> $O/r2_progress.log
       PYTHONPATH=$d:/tmp/kt_qa timeout ${T:-1800} .env/bin/python /tmp/kt_qa/$n.py "$@" > $O/r2_$n.txt 2>&1; echo "EXIT $?" >> $O/r2_$n.txt; }
sy() { reset_limits; local n=$1; shift; echo "[$(date +%H:%M:%S)] $n" >> $O/r2_progress.log
       (cd /tmp && timeout ${T:-1800} python3 /tmp/kt_qa/$n.py "$@") > $O/r2_$n.txt 2>&1; echo "EXIT $?" >> $O/r2_$n.txt; }
sy sec_live $B $O/ids.json
for n in ripple fuzz_invoice cross_fields xss_names min_price csv_inject uploads flood sessions ops ops2 conc conc_returns states; do dj $n $B; done
if [ "$s" = "ims" ]; then
  KEY=$(PYTHONPATH=$d .env/bin/python manage.py create_offline_device --tenant-id 1 --name kt-r2 --settings=kt_settings 2>/dev/null | grep -oE '[A-Z0-9]{5}(-[A-Z0-9]{5}){3}' | tail -1)
  echo "device key: $KEY" >> $O/r2_progress.log
  dj sync_api $B "$KEY"
fi
T=7200 dj perm_matrix $B
T=3600 dj cross_tenant $B
sy pw_offline_cdn $B
sy pw_labels $B
sy pw_fab_cover $B
sy pw_small_mobile $B
sy hidden_data $B $d/out_r1/hidden_tables.json $O/hidden_data.json
for mode in build measure; do echo "[$(date +%H:%M:%S)] volume $mode" >> $O/r2_progress.log
  PYTHONPATH=$d:/tmp/kt_qa timeout 7200 .env/bin/python /tmp/kt_qa/volume.py $mode $B > $O/r2_volume_$mode.txt 2>&1; echo "EXIT $?" >> $O/r2_volume_$mode.txt; done
dj backup_restore $B
echo "[$(date +%H:%M:%S)] DONE" >> $O/r2_progress.log
