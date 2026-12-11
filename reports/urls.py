from django.urls import path

from . import views

urlpatterns = [
    path("reports/", views.report_index, name="report_index"),
    path("reports/<slug:slug>/", views.report_page, name="report_page"),
    path("reports/<slug:slug>/csv/", views.report_csv, name="report_csv"),
    path("reports/<slug:slug>/pdf/", views.report_pdf, name="report_pdf"),
]
