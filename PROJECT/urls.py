"""
URL configuration for ENJAZ project.
"""
from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from apps.core.views import service_worker, pwa_manifest
from apps.sales.share_views import public_document, public_document_pdf

urlpatterns = [
    # PWA
    path('sw.js', service_worker, name='service_worker'),
    path('manifest.json', pwa_manifest, name='pwa_manifest'),

    # رابط المستند العام المرسل للعميل: فاتورة أو عرض سعر أو كشف حساب (موقَّع، 30 يوماً)
    path('i/<str:token>/', public_document, name='public_document'),
    path('i/<str:token>/pdf/', public_document_pdf, name='public_document_pdf'),

    # Admin
    path('DDQR9KHA/', admin.site.urls),
    
    # Apps
    path('', include('apps.core.urls')),
    path('accounts/', include('apps.accounts.urls')),
    path('customers/', include('apps.customers.urls')),
    path('suppliers/', include('apps.suppliers.urls')),
    path('agents/', include('apps.agents.urls')),
    path('stocks/', include('apps.stocks.urls')),
    path('items/', include('apps.items.urls')),
    path('data-import/', include('apps.data_import.urls')),
    path('catalog/', include('apps.catalog.urls')),
    path('purchases/', include('apps.purchases.urls')),
    path('requisitions/', include('apps.requisitions.urls')),
    path('branch-transfers/', include('apps.branch_transfers.urls')),
    path('sales/', include('apps.sales.urls')),
    path('reports/', include('apps.sales.reports_urls')),
    path('insurance/', include('apps.insurance.urls')),
    path('treasury/', include('apps.treasury.urls')),
    path('bank-accounts/', include('apps.bank_accounts.urls')),
    path('expenses/', include('apps.expenses.urls')),
    path('notifications/', include('apps.notifications.urls')),
    path('circulars/', include('apps.circulars.urls')),
    path('portal/', include('apps.portal.urls')),
    path('ai/', include('apps.ai.urls')),
    path('store/', include('apps.store.urls')),
    path('employees/', include('apps.employees.urls')),
]

# Serve media files in development
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATICFILES_DIRS[0] if settings.STATICFILES_DIRS else settings.STATIC_ROOT)
