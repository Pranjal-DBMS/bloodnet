import os

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import GROUP, BloodBank, BloodSavingsAccount, BloodStock, Donor, User, Volunteer


class Command(BaseCommand):
    help = "Create fictional demo accounts using DEMO_PASSWORD from environment."

    @transaction.atomic
    def handle(self, *args, **kwargs):
        password = os.getenv("DEMO_PASSWORD")
        if not password or len(password) < 12:
            raise CommandError("Set DEMO_PASSWORD (12+ characters) first.")
        for name, role in [
            ("admin", "Admin"),
            ("bank1", "Blood_Bank"),
            ("bank2", "Blood_Bank"),
            ("donor", "Donor"),
            ("volunteer", "Volunteer"),
        ]:
            u, created = User.objects.get_or_create(
                email=f"{name}@example.invalid",
                defaults={
                    "username": name,
                    "first_name": name.title(),
                    "role": role,
                    "is_superuser": role == "Admin",
                    "is_staff": role == "Admin",
                },
            )
            if created:
                u.set_password(password)
                u.save()
            if role == "Blood_Bank":
                b, _ = BloodBank.objects.get_or_create(
                    user=u,
                    defaults={
                        "bank_name": name.title() + " Demo Blood Bank",
                        "license_number": "DEMO-" + name,
                        "contact_person": "Demo Contact",
                        "address": "Fictional address",
                        "city": "Lucknow",
                        "state": "Uttar Pradesh",
                        "verification_status": "Approved",
                    },
                )
                for g, _ in GROUP:
                    BloodStock.objects.get_or_create(
                        blood_bank=b,
                        blood_group=g,
                        blood_component="RBC",
                        defaults={"available_units": 10},
                    )
            elif role == "Donor":
                d, _ = Donor.objects.get_or_create(
                    user=u,
                    defaults={"blood_group": "O+", "address": "Demo address", "city": "Lucknow"},
                )
                BloodSavingsAccount.objects.get_or_create(
                    donor=d, defaults={"account_number": "DEMO-001"}
                )
            elif role == "Volunteer":
                Volunteer.objects.get_or_create(
                    user=u, defaults={"address": "Demo address", "city": "Lucknow"}
                )
        self.stdout.write(self.style.SUCCESS("Demo accounts created."))
