"""
Core URLs
"""
from django.urls import path
from . import views, survey_views, billing_views

app_name = 'core'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('admin-dashboard/', views.admin_dashboard, name='admin_dashboard'),
    path('subscription-expired/', views.subscription_expired, name='subscription_expired'),
    path('terms/', views.terms_of_service, name='terms_of_service'),
    path('verify/<str:kind>/<str:number>/<str:sig>/', billing_views.verify_document, name='verify_document'),
    path('no-tenant/', views.no_tenant, name='no_tenant'),
    path('no-permission/', views.no_permission, name='no_permission'),
    path('pending-approval/', views.pending_approval, name='pending_approval'),
    path('settings/tenant/', views.tenant_settings, name='tenant_settings'),
    path('settings/tenant/api/update/', views.tenant_settings_update_api, name='tenant_settings_update_api'),
    path('settings/tenant/api/upload-logo/', views.tenant_logo_upload_api, name='tenant_logo_upload_api'),
    path('settings/tenant/api/exchange-rate/', views.exchange_rate_update_api, name='exchange_rate_update_api'),
    path('settings/exchange-rate/', views.exchange_rate_page, name='exchange_rate_page'),
    path('settings/exchange-rate/history/', views.exchange_rate_history_api, name='exchange_rate_history_api'),
    path('subscription/', views.subscription_info, name='subscription'),
    path('pricing/', views.pricing, name='pricing'),
    path('about/', views.about, name='about'),
    path('analytics/', views.analytics, name='analytics'),

    # Branches (الفروع)
    path('branches/', views.branch_list, name='branch_list'),
    path('branches/api/table/', views.branch_table_api, name='branch_table_api'),
    path('branches/api/create/', views.branch_create_api, name='branch_create_api'),
    path('branches/api/<int:pk>/detail/', views.branch_detail_api, name='branch_detail_api'),
    path('branches/api/<int:pk>/update/', views.branch_update_api, name='branch_update_api'),
    path('branches/api/<int:pk>/delete/', views.branch_delete_api, name='branch_delete_api'),
    path('branches/api/<int:pk>/assign-manager/', views.branch_assign_manager_api, name='branch_assign_manager_api'),

    # Tenant management (superuser)
    path('tenants/', views.tenant_list, name='tenant_list'),
    path('tenants/api/table/', views.tenant_table_api, name='tenant_table_api'),
    path('tenants/api/create/', views.tenant_create_api, name='tenant_create_api'),
    path('tenants/api/<int:pk>/detail/', views.tenant_detail_api, name='tenant_detail_api'),
    path('tenants/api/<int:pk>/update/', views.tenant_update_api, name='tenant_update_api'),
    path('tenants/api/<int:pk>/delete/', views.tenant_delete_api, name='tenant_delete_api'),
    path('tenants/api/<int:pk>/suspend/', views.tenant_suspend_api, name='tenant_suspend_api'),
    path('tenants/api/<int:pk>/ai-pause/', views.tenant_ai_pause_api, name='tenant_ai_pause_api'),
    path('tenants/api/<int:pk>/approve/', views.tenant_approve_api, name='tenant_approve_api'),
    path('tenants/api/<int:pk>/renew/', views.tenant_renew_api, name='tenant_renew_api'),

    # System — Users
    path('system/users/', views.admin_users, name='admin_users'),
    path('system/users/api/create/', views.admin_user_create, name='admin_user_create'),
    path('system/users/api/<int:pk>/detail/', views.admin_user_detail_api, name='admin_user_detail_api'),
    path('system/users/api/<int:pk>/toggle-active/', views.admin_user_toggle_active, name='admin_user_toggle_active'),
    path('system/users/api/staff/create/', views.admin_staff_save, name='admin_staff_create'),
    path('system/users/api/staff/<int:pk>/update/', views.admin_staff_save, name='admin_staff_update'),

    # System — Support
    path('system/support/', views.admin_support, name='admin_support'),
    path('system/support/<int:pk>/', views.admin_support_detail, name='admin_support_detail'),

    # Tenant — Support
    path('support/', views.tenant_support, name='tenant_support'),
    path('support/new/', views.tenant_support_create, name='tenant_support_create'),
    path('support/<int:pk>/', views.tenant_support_detail, name='tenant_support_detail'),

    # System — Reports
    path('system/reports/subscriptions/', views.admin_report_subscriptions, name='admin_report_subscriptions'),
    path('system/reports/revenue/', views.admin_report_revenue, name='admin_report_revenue'),
    path('system/reports/activity/', views.admin_report_activity, name='admin_report_activity'),

    # System — Admin Notifications
    path('system/notifications/', views.admin_notifications, name='admin_notifications'),
    path('system/notifications/api/mark-read/<int:pk>/', views.admin_notifications_mark_read, name='admin_notifications_mark_read'),
    path('system/notifications/api/mark-all-read/', views.admin_notifications_mark_all_read, name='admin_notifications_mark_all_read'),
    path('system/notifications/api/unread/', views.admin_notifications_api, name='admin_notifications_api'),

    # System — Payments (مدفوعات الاشتراكات اليدوية + الإيصالات)
    path('system/payments/', billing_views.admin_payments, name='admin_payments'),
    path('system/payments/api/create/', billing_views.admin_payment_create_api, name='admin_payment_create_api'),
    path('system/payments/<int:pk>/receipt/', billing_views.admin_payment_receipt, name='admin_payment_receipt'),
    path('system/payments/api/<int:pk>/email/', billing_views.admin_payment_email_api, name='admin_payment_email_api'),
    path('system/payments/api/<int:pk>/void/', billing_views.admin_payment_void_api, name='admin_payment_void_api'),

    # System — Invoices (مطالبات السداد)
    path('system/invoices/', billing_views.admin_invoices, name='admin_invoices'),
    path('system/invoices/api/create/', billing_views.admin_invoice_create_api, name='admin_invoice_create_api'),
    path('system/invoices/<int:pk>/pdf/', billing_views.admin_invoice_pdf, name='admin_invoice_pdf'),
    path('system/invoices/api/<int:pk>/void/', billing_views.admin_invoice_void_api, name='admin_invoice_void_api'),

    # System — Broadcasts (إشعارات المنصة للمشتركين)
    path('system/broadcasts/', billing_views.admin_broadcasts, name='admin_broadcasts'),
    path('system/broadcasts/api/send/', billing_views.admin_broadcast_send_api, name='admin_broadcast_send_api'),

    # System — Audit & Settings
    path('system/audit-log/', views.admin_audit_log, name='admin_audit_log'),
    path('system/settings/', views.admin_settings, name='admin_settings'),
    path('system/settings/api/update/', views.admin_settings_update_api, name='admin_settings_update_api'),

    # System — Backup
    path('system/exchange-rates/', views.admin_exchange_rates, name='admin_exchange_rates'),
    path('system/backup/', views.admin_backup, name='admin_backup'),
    path('system/backup/<str:tenant_slug>/', views.admin_backup_detail, name='admin_backup_detail'),
    path('system/backup/<str:tenant_slug>/create/', views.admin_backup_create_api, name='admin_backup_create_api'),
    path('system/data-reset/<str:tenant_slug>/', views.admin_data_reset, name='admin_data_reset'),
    path('system/data-reset/<str:tenant_slug>/api/run/', views.admin_data_reset_api, name='admin_data_reset_api'),
    path('system/backup/restore/<int:backup_id>/', views.admin_backup_restore_api, name='admin_backup_restore_api'),
    path('system/backup/delete/<int:backup_id>/', views.admin_backup_delete_api, name='admin_backup_delete_api'),
    path('system/backup/download/<int:backup_id>/', views.admin_backup_download, name='admin_backup_download'),

    # System — Training
    path('system/training/', views.admin_training, name='admin_training'),

    # System — Marketing
    path('system/marketing/social-posts/', views.admin_marketing_posts, name='admin_marketing_posts'),
    path('system/marketing/social-posts/api/create/', views.admin_marketing_post_create, name='admin_marketing_post_create'),
    path('system/marketing/social-posts/api/<int:pk>/update/', views.admin_marketing_post_update, name='admin_marketing_post_update'),
    path('system/marketing/social-posts/api/<int:pk>/delete/', views.admin_marketing_post_delete, name='admin_marketing_post_delete'),
    path('system/marketing/social-posts/api/generate/', views.admin_marketing_post_generate, name='admin_marketing_post_generate'),
    path('system/marketing/social-posts/api/<int:pk>/publish/', views.admin_marketing_post_publish, name='admin_marketing_post_publish'),
    path('system/marketing/social-posts/api/<int:pk>/unpublish/', views.admin_marketing_post_unpublish, name='admin_marketing_post_unpublish'),

    # System — Client surveys (استبيانات تعريف العملاء المستهدفين)
    path('system/marketing/surveys/', survey_views.admin_surveys, name='admin_surveys'),
    path('system/marketing/surveys/api/create/', survey_views.admin_survey_create, name='admin_survey_create'),
    path('system/marketing/surveys/api/<int:pk>/delete/', survey_views.admin_survey_delete, name='admin_survey_delete'),
    path('system/marketing/surveys/api/<int:pk>/resend/', survey_views.admin_survey_resend, name='admin_survey_resend'),
    path('system/marketing/surveys/<int:pk>/pdf/', survey_views.admin_survey_pdf, name='admin_survey_pdf'),
    # رابط عام للعميل (بلا تسجيل دخول)
    path('survey/<str:token>/', survey_views.survey_public, name='survey_public'),

    # Tenant Backup (manual — all plans)
    path('settings/backup/create/', views.tenant_backup_create_api, name='tenant_backup_create_api'),
    path('settings/backup/download/<int:backup_id>/', views.tenant_backup_download, name='tenant_backup_download'),
    path('settings/backup/delete/<int:backup_id>/', views.tenant_backup_delete_api, name='tenant_backup_delete_api'),

    # Help panel tracking
    path('help/open/', views.help_open_track, name='help_open_track'),
]
