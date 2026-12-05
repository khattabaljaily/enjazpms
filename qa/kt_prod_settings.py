# Production-like settings for check --deploy: the values production secrets.json sets; everything else from code.
from kt_settings import *  # noqa
DEBUG = False
ALLOWED_HOSTS = ['pms.enjaztechnology.com']
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
