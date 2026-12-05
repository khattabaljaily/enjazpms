#!/usr/bin/env bash
# usage: kt_serve.sh pms|ims port — live server on the isolated DB, DEBUG=False, under coverage
s=$1; p=$2; d=/tmp/${s}_kt; cd $d/src
CS=$(ls -d /tmp/kt-cov/lib/python3*/site-packages)
exec env PYTHONPATH=$d:$CS COVERAGE_RCFILE=$d/.coveragerc .env/bin/python -m coverage run manage.py runserver 127.0.0.1:$p --noreload --settings=kt_settings > $d/out/server.log 2>&1
