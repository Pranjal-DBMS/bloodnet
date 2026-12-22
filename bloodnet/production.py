"""Production settings for a TLS-terminating Render web service."""

import os

import dj_database_url

from . import settings as base
from .settings import *  # noqa: F403

DEBUG = False
DEMO_MODE = True
ALLOWED_HOSTS = [os.environ["RENDER_EXTERNAL_HOSTNAME"]]
CSRF_TRUSTED_ORIGINS = [f"https://{ALLOWED_HOSTS[0]}"]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 3600
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
DATABASES = {
    "default": dj_database_url.parse(
        os.environ["DATABASE_URL"], conn_max_age=60, conn_health_checks=True
    )
}
MIDDLEWARE = list(base.MIDDLEWARE)
MIDDLEWARE.insert(1, "whitenoise.middleware.WhiteNoiseMiddleware")
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
# Never log password reset URLs if no mail provider is configured.
if not base.EMAIL_HOST and base.EMAIL_BACKEND != "core.brevo.BrevoBackend":
    EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
