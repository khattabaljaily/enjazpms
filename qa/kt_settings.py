# Enjaz Comprehensive Test isolation settings — imports the project settings and isolates them.
from PROJECT.settings import *  # noqa
import os
DEBUG = os.environ.get('KT_DEBUG') == '1'
ALLOWED_HOSTS = ['127.0.0.1', 'localhost']
CSRF_TRUSTED_ORIGINS = ['http://127.0.0.1:8765', 'http://127.0.0.1:8766', 'http://localhost:8765']
DATABASES['default'] = dict(DATABASES['default'], NAME='kt_pms', TEST={'NAME': 'test_kt_pms'})
EMAIL_BACKEND = 'django.core.mail.backends.filebased.EmailBackend'
EMAIL_FILE_PATH = '/tmp/pms_kt/mail'
MEDIA_ROOT = '/tmp/pms_kt/media'
STATIC_ROOT = '/tmp/pms_kt/static'
DEEPSEEK_API_KEY = os.environ.get('KT_AI_KEY', '')
DEEPSEEK_API_URL = os.environ.get('KT_AI_URL', 'http://127.0.0.1:9/none')
PUBLIC_BASE_URL = 'https://kt-test.invalid'   # https كما في الإنتاج (اختبار رابط QR يشترطه)
SECURE_SSL_REDIRECT = False
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
# serve the collected (hashed) static files like production does, so DEBUG=False pages are styled
MIDDLEWARE = list(MIDDLEWARE)
MIDDLEWARE.insert(MIDDLEWARE.index('django.middleware.security.SecurityMiddleware') + 1, 'whitenoise.middleware.WhiteNoiseMiddleware')
