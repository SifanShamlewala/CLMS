from django.urls import path

from . import balance_views, application_views, approval_views, audit_views, notification_views, views, workload_views

urlpatterns = [
    # Setup: balances
    path("setup/balances/overview/", balance_views.balance_overview_page, name="balance_overview"),
    path("setup/balances/export/", balance_views.balance_export, name="balance_export"),
    path("setup/balances/import/", balance_views.balance_import_page, name="balance_import"),
    path("setup/balances/import/template/", balance_views.balance_import_template, name="balance_import_template"),
    path("setup/balances/", views.balance_list, name="balance_list"),
    path("setup/balances/new/", views.balance_create, name="balance_create"),
    path("setup/balances/<int:pk>/edit/", views.balance_edit, name="balance_edit"),
    # Leave applications
    path("leaves/apply/", application_views.leave_apply, name="leave_apply"),
    path("leaves/mine/", application_views.leave_mine, name="leave_mine"),
    path("leaves/<int:pk>/", application_views.leave_detail, name="leave_detail"),
    path("leaves/<int:pk>/reverse/", application_views.leave_reverse, name="leave_reverse"),
    path("leaves/<int:pk>/cancel/", application_views.leave_cancel, name="leave_cancel"),
    path("leaves/<int:pk>/edit/", application_views.leave_edit, name="leave_edit"),
    path("leaves/<int:pk>/delete/", application_views.leave_delete, name="leave_delete"),
    # Workload cover
    path("leaves/<int:pk>/workload/assign/", application_views.workload_assign, name="workload_assign"),
    path("leaves/<int:pk>/workload/transfer/", application_views.workload_transfer, name="workload_transfer"),
    path("workload/", workload_views.workload_inbox, name="workload_inbox"),
    path("workload/<int:pk>/decide/", workload_views.workload_decide, name="workload_decide"),
    path("workload/<int:pk>/remove/", application_views.workload_remove, name="workload_remove"),
    # Review queues and decisions
    path("hod/", approval_views.hod_queue, name="hod_queue"),
    path("principal/", approval_views.principal_queue, name="principal_queue"),
    path("leaves/<int:pk>/decide/", approval_views.leave_decide, name="leave_decide"),
    # Notifications and the audit trail
    path("notifications/", notification_views.notification_list, name="notification_list"),
    path("notifications/read-all/", notification_views.notification_read_all, name="notification_read_all"),
    path("notifications/<int:pk>/open/", notification_views.notification_open, name="notification_open"),
    path("audit/", audit_views.audit_list, name="audit_list"),
]
