import os

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import User


class Command(BaseCommand):
    help = "Create the first admin on an empty deployment without changing existing accounts."

    @transaction.atomic
    def handle(self, *args, **options):
        if User.objects.exists():
            return
        password = os.environ.get("INITIAL_ADMIN_PASSWORD", "")
        if len(password) < 24:
            raise CommandError("Use a generated initial admin password of at least 24 characters.")
        email = os.getenv("INITIAL_ADMIN_EMAIL", "").strip().lower()
        try:
            validate_email(email)
        except ValidationError as exc:
            raise CommandError("Set INITIAL_ADMIN_EMAIL to a valid address.") from exc
        if len(email) > 254 or email.endswith(".invalid"):
            raise CommandError("Use a real administrator email.")
        validate_password(password)
        User.objects.create_superuser(
            username="demo_admin",
            email=email,
            password=password,
            role="Admin",
        )
