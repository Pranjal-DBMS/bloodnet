import os

from django.contrib.auth.password_validation import validate_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import User


class Command(BaseCommand):
    help = "Create the first demo admin on an empty deployment without changing existing accounts."

    @transaction.atomic
    def handle(self, *args, **options):
        if User.objects.exists():
            return
        password = os.environ.get("INITIAL_ADMIN_PASSWORD", "")
        if len(password) < 24:
            raise CommandError("Use a generated initial admin password of at least 24 characters.")
        validate_password(password)
        User.objects.create_superuser(
            username="demo_admin",
            email="admin@example.invalid",
            password=password,
            role="Admin",
        )
