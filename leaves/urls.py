from django.urls import path

from . import (
    balance_views, application_views, approval_views, audit_views, email_log_views, notification_views, timetable_views,
    transfer_views, views, workload_views,
)

urlpatterns = [
    # Setup: balances
    path("setup/balances/overview/", balance_views.balance_overview_page, name="balance_overview"),
    path("setup/balances/export/", balance_views.balance_export, name="balance_export"),
    path("setup/balances/import/", balance_views.balance_import_page, name="balance_import"),
    path("setup/balances/import/template/", balance_views.balance_import_template, name="balance_import_template"),
    path("setup/balances/", views.balance_list, name="balance_list"),
    path("setup/balances/new/", views.balance_create, name="balance_create"),
    path("setup/balances/<int:pk>/edit/", views.balance_edit, name="balance_edit"),
    # Setup: weekly timetable (changes request 4A)
    path("setup/timetable/", timetable_views.timetable_list, name="timetable_list"),
    path("setup/timetable/new/", timetable_views.timetable_create, name="timetable_create"),
    path("setup/timetable/export/", timetable_views.timetable_export, name="timetable_export"),
    path("setup/timetable/import/", timetable_views.timetable_import_page, name="timetable_import"),
    path("setup/timetable/import/template/", timetable_views.timetable_import_template, name="timetable_import_template"),
    path("setup/timetable/<int:pk>/edit/", timetable_views.timetable_edit, name="timetable_edit"),
    path("setup/timetable/<int:pk>/toggle/", timetable_views.timetable_toggle, name="timetable_toggle"),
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
    path("leaves/<int:pk>/workload/cover/", application_views.workload_cover, name="workload_cover"),
    # Transfer requests (changes request 4B)
    path("workload/<int:pk>/transfer-request/", transfer_views.transfer_request_new, name="transfer_request_new"),
    path("transfers/", transfer_views.transfer_queue, name="transfer_queue"),
    path("transfers/<int:pk>/decide/", transfer_views.transfer_decide, name="transfer_decide"),
    path("transfers/<int:pk>/cancel/", transfer_views.transfer_request_cancel, name="transfer_request_cancel"),
    # Review queues and decisions
    path("hod/", approval_views.hod_queue, name="hod_queue"),
    path("principal/", approval_views.principal_queue, name="principal_queue"),
    path("leaves/<int:pk>/decide/", approval_views.leave_decide, name="leave_decide"),
    # Notifications and the audit trail
    path("notifications/", notification_views.notification_list, name="notification_list"),
    path("notifications/read-all/", notification_views.notification_read_all, name="notification_read_all"),
    path("notifications/<int:pk>/open/", notification_views.notification_open, name="notification_open"),
    path("notifications/emails/", email_log_views.email_log, name="email_log"),
    path("notifications/emails/retry-failed/", email_log_views.email_retry_failed, name="email_retry_failed"),
    path("notifications/emails/<int:pk>/retry/", email_log_views.email_retry, name="email_retry"),
    path("audit/", audit_views.audit_list, name="audit_list"),
]
