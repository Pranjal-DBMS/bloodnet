import os

from django.contrib.auth.hashers import check_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import DemoAdminRecovery, User


class Command(BaseCommand):
    help = "Apply a one-time password from the hosting environment to the demo admin only."

    @transaction.atomic
    def handle(self, *args, **options):
        password = os.environ.get("DEMO_ADMIN_RESET_PASSWORD", "")
        if not password:
            return

        admin = User.objects.select_for_update().filter(
            username="demo_admin",
            email="admin@example.invalid",
            role="Admin",
            is_superuser=True,
            is_staff=True,
            is_active=True,
        ).first()
        if admin is None:
            self.stderr.write("Recovery skipped. No eligible active demo administrator.")
            return

        try:
            if len(password) < 24 or len(password) > 128 or password.strip() != password:
                raise ValidationError("Invalid recovery password.")
            validate_password(password, user=admin)
        except ValidationError:
            self.stderr.write("Recovery skipped. Use a fresh generated password of 24-128 characters.")
            return

        for encoded in DemoAdminRecovery.objects.order_by("-pk").values_list("password_hash", flat=True):
            if check_password(password, encoded):
                self.stdout.write("Recovery already consumed. Remove DEMO_ADMIN_RESET_PASSWORD.")
                return

        admin.set_password(password)
        admin.save(update_fields=["password"])
        DemoAdminRecovery.objects.create(password_hash=admin.password)
        self.stdout.write("Demo admin recovery applied. Remove DEMO_ADMIN_RESET_PASSWORD.")
