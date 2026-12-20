import secrets
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from .models import User


class DemoAdminTests(TestCase):
    def test_bootstrap_only_once(self):
        password = secrets.token_urlsafe(32)
        with patch.dict("os.environ", INITIAL_ADMIN_PASSWORD=password):
            call_command("bootstrap_demo_admin")
        user = User.objects.get()
        self.assertTrue(user.is_superuser)
        self.assertTrue(user.check_password(password))
        with patch.dict("os.environ", INITIAL_ADMIN_PASSWORD=secrets.token_urlsafe(32)):
            call_command("bootstrap_demo_admin")
        self.assertTrue(User.objects.get().check_password(password))

    def test_never_promote_an_existing_user(self):
        User.objects.create_user(username="existing", email="admin@example.invalid")
        call_command("bootstrap_demo_admin")
        self.assertFalse(User.objects.get().is_superuser)

    def test_reject_missing_password(self):
        with patch.dict("os.environ", INITIAL_ADMIN_PASSWORD=""):
            with self.assertRaises(CommandError):
                call_command("bootstrap_demo_admin")
