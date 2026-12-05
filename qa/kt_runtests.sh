#!/usr/bin/env bash
# usage: kt_runtests.sh pms|ims — project's own test.sh targets, isolated settings, under coverage
s=$1; d=/tmp/${s}_kt; cd $d/src
CS=$(ls -d /tmp/kt-cov/lib/python3*/site-packages)
T=$(sed -n '/^TARGETS=(/,/^)/p' scripts/test.sh | grep -v "TARGETS=(\|^)" | tr '\n' ' ')
PYTHONPATH=$d:$CS COVERAGE_RCFILE=$d/.coveragerc timeout 4h .env/bin/python -m coverage run manage.py test $T --settings=kt_settings --noinput -v 1 > $d/out/tests.log 2>&1
echo "EXIT $?" >> $d/out/tests.log
