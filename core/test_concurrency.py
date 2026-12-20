from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless

from django.core.exceptions import ValidationError
from django.db import connection, connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from . import services
from .models import (
    BloodBank,
    BloodRedemption,
    BloodSavingsAccount,
    BloodStock,
    Donation,
    Donor,
    EmergencyBloodRequest,
    Notification,
    User,
)


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locks")
@override_settings(
    BLOOD_CREDITS_PER_DONATION=1, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"
)
class ConcurrentRequests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create(
            username="testdonor", email="test@example.invalid", role="Donor"
        )
        donor = Donor.objects.create(user=self.user, city="Lucknow", blood_group="O+")
        self.account = BloodSavingsAccount.objects.create(donor=donor, account_number="QA1")
        self.banks = []
        for name in ("first", "second"):
            user = User.objects.create(
                username=name, email=name + "@example.invalid", role="Blood_Bank"
            )
            bank = BloodBank.objects.create(
                user=user,
                city="Lucknow",
                bank_name=name,
                license_number=name,
                verification_status="Approved",
            )
            services.change(bank, "O+", "RBC", 1, "Adjustment")
            self.banks.append(bank)

    def race(self, operation):
        start = Barrier(2, timeout=10)

        def worker(i):
            try:
                start.wait()
                operation(i)
                return True
            except ValidationError:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(worker, range(2)), [True, False])

    def test_last_unit(self):
        self.race(lambda i: services.change(self.banks[0], "O+", "RBC", -1, "Issue"))
        self.assertEqual(BloodStock.objects.get(blood_bank=self.banks[0]).available_units, 0)

    def test_duplicate_verification_and_reservation(self):
        bank = self.banks[0]
        donation = Donation.objects.create(
            donor=self.account.donor,
            blood_bank=bank,
            donation_date=timezone.localdate(),
            donation_reference="RACE-001",
            blood_group="O+",
            donated_units=1,
        )
        self.race(lambda i: services.verify(donation, bank.user, True))
        self.account.refresh_from_db()
        self.assertEqual(self.account.total_credits, 1)
        self.race(
            lambda i: services.reserve(
                BloodRedemption(
                    account=self.account,
                    blood_bank=self.banks[i],
                    recipient_name="Test",
                    hospital_name="Demo",
                    blood_group="O+",
                    blood_component="RBC",
                    required_units=1,
                ),
                self.user,
            )
        )
        self.account.refresh_from_db()
        self.assertEqual(self.account.reserved_credits, 1)
        self.assertEqual(BloodRedemption.objects.count(), 1)

    def test_emergency_alert_and_competing_acceptance(self):
        self.client.force_login(self.user)
        Notification.objects.all().delete()
        result = self.client.post(
            "/records/emergencies/new/",
            dict(
                patient_name="Test",
                hospital_name="Demo",
                location="Demo road",
                city="Lucknow",
                urgency_level="Critical",
                required_datetime=(timezone.localtime() + timedelta(hours=2)).strftime(
                    "%Y-%m-%dT%H:%M"
                ),
                blood_group="O+",
                blood_component="RBC",
                required_units=1,
            ),
        )
        self.assertEqual(result.status_code, 302)
        for bank in self.banks:
            self.assertEqual(Notification.objects.filter(user=bank.user).count(), 1)
        req = EmergencyBloodRequest.objects.get()
        self.race(lambda i: services.emergency(req, self.banks[i].user, "Accepted"))
        req.refresh_from_db()
        self.assertEqual(req.status, "Accepted")
        self.assertIn(req.assigned_blood_bank, self.banks)
