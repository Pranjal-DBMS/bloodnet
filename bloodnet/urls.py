from django.contrib.auth import views as auth
from django.urls import path

from core import views as v
from core.admin_email import admin_email
from core.idle import session_status

from .health import health

reset_template = "core/password_recovery.html"

urlpatterns = [
    path("healthz/", health, name="health"),
    path(
        "forgot-password/",
        v.PasswordRecoveryView.as_view(
            template_name=reset_template,
            email_template_name="core/reset_email.txt",
            subject_template_name="core/reset_subject.txt",
        ),
        name="password_reset",
    ),
    path(
        "forgot-password/sent/",
        auth.PasswordResetDoneView.as_view(template_name=reset_template),
        name="password_reset_done",
    ),
    path(
        "reset/<uidb64>/<token>/",
        auth.PasswordResetConfirmView.as_view(template_name=reset_template),
        name="password_reset_confirm",
    ),
    path(
        "reset/complete/",
        auth.PasswordResetCompleteView.as_view(template_name=reset_template),
        name="password_reset_complete",
    ),
    path("api/address-search/", v.address_search, name="address_search"),
    path("", v.home, name="home"),
    path("session/status/", session_status, name="session_status"),
    path("login/", v.BloodNetLoginView.as_view(), name="login"),
    path("api/reverse-geocode/", v.reverse_geocode, name="reverse_geocode"),
    path("logout/", auth.LogoutView.as_view(), name="logout"),
    path("password/", v.BloodNetPasswordChangeView.as_view(), name="password"),
    path("notifications/", v.notifications, name="notifications"),
    path("notifications/<int:pk>/read/", v.mark_notification_read, name="mark_notification_read"),
    path(
        "notifications/read-all/", v.mark_all_notifications_read, name="mark_all_notifications_read"
    ),
    path("records/<str:k>/<int:pk>/", v.detail, name="detail"),
    path("camps/<int:pk>/edit/", v.edit_camp, name="edit_camp"),
    path("nearby-blood-banks/", v.nearby_blood_banks, name="nearby_blood_banks"),
    path(
        "donations/<int:pk>/process-stock/",
        v.process_donation_stock_view,
        name="process_donation_stock",
    ),
    path("register/<str:role>/", v.register, name="register"),
    path("dashboard/", v.dashboard, name="dashboard"),
    path("account/email/", admin_email, name="admin_email"),
    path("profile/", v.profile, name="profile"),
    path("records/<str:k>/", v.listing, name="listing"),
    path("records/<str:k>/new/", v.create, name="create"),
    path("records/<str:k>/<int:pk>/action/", v.act, name="act"),
    path("receipt/<int:pk>/", v.receipt, name="receipt"),
]
