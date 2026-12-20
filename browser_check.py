"""Run from the manage.py directory with Node and Chrome installed on Windows."""

import json
import os
import secrets
import subprocess
import tempfile
import threading
from datetime import timedelta
from wsgiref.simple_server import WSGIRequestHandler, make_server

import django
from django.conf import settings
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.management import call_command
from django.core.wsgi import get_wsgi_application
from django.test import Client
from django.utils import timezone


def main():
    os.environ["DJANGO_SETTINGS_MODULE"] = "bloodnet.settings"
    os.environ["DEMO_PASSWORD"] = secrets.token_urlsafe()
    settings.DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": "file:browser?mode=memory&cache=shared",
            "OPTIONS": {"uri": True},
        }
    }
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.DEBUG = True
    settings.SESSION_COOKIE_SECURE = settings.CSRF_COOKIE_SECURE = False
    settings.ALLOWED_HOSTS = ["127.0.0.1"]
    django.setup()

    from core.models import (
        BloodBank,
        BloodExchangeRequest,
        BloodRedemption,
        BloodSavingsAccount,
        BloodStock,
        CampCollaboration,
        Donation,
        DonationCamp,
        EmergencyBloodRequest,
        User,
        VolunteerParticipation,
    )

    class Quiet(WSGIRequestHandler):
        def log_message(self, *args):
            pass

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        settings.MEDIA_ROOT = tmp
        call_command("migrate", verbosity=0)
        call_command("seed_demo")
        for i, bank in enumerate(BloodBank.objects.order_by("pk")):
            bank.latitude, bank.longitude = 26.9 - i * 0.1, 80.9
            bank.save()
        keys = {}
        for user in User.objects.all():
            client = Client()
            client.force_login(user)
            keys[user.username] = client.cookies["sessionid"].value
        server = make_server(
            "127.0.0.1", 0, StaticFilesHandler(get_wsgi_application()), handler_class=Quiet
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        today = timezone.localdate()
        for phase in (1, 2):
            data = dict(
                keys=keys,
                phase=phase,
                today=str(today),
                tomorrow=str(today + timedelta(days=1)),
                port=server.server_port,
                profile=os.path.join(tmp, "profile" + str(phase)),
            )
            subprocess.run(
                ["node", "browser_check.cjs"],
                input=json.dumps(data),
                text=True,
                check=True,
                timeout=85,
            )
            if phase == 1:
                assert Donation.objects.get().verification_status == "Verified"
                assert BloodRedemption.objects.get().status == "Issued"
                assert BloodSavingsAccount.objects.get().redeemed_credits == 1
                assert EmergencyBloodRequest.objects.get().status == "Fulfilled"
                assert BloodExchangeRequest.objects.get().status == "Completed"
                assert (
                    BloodStock.objects.get(blood_bank_id=1, blood_group="O+").available_units == 7
                )
                assert CampCollaboration.objects.get().status == "Approved"
                assert VolunteerParticipation.objects.get().status == "Approved"
                # Simulate the collection date after both approvals.
                DonationCamp.objects.update(camp_date=today - timedelta(days=1))
            else:
                assert Donation.objects.get(camp__isnull=False).verification_status == "Verified"
        print("Browser workflow database checks passed")


if __name__ == "__main__":
    main()
