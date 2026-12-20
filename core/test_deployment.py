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


class DemoRecoveryTests(TestCase):
    def setUp(self):
        self.original = secrets.token_urlsafe(32)
        with patch.dict("os.environ", INITIAL_ADMIN_PASSWORD=self.original):
            call_command("bootstrap_demo_admin")
        self.user = User.objects.get()

    def recover(self, password):
        from io import StringIO

        output = StringIO()
        with patch.dict("os.environ", DEMO_ADMIN_RESET_PASSWORD=password):
            call_command("recover_demo_admin", stdout=output, stderr=output)
        if password:
            self.assertNotIn(password, output.getvalue())
        self.user.refresh_from_db()

    def test_recovery_login_and_session_invalidation(self):
        self.client.force_login(self.user)
        fresh = secrets.token_urlsafe(32)
        self.recover(fresh)
        self.assertFalse(self.user.check_password(self.original))
        self.assertEqual(self.client.get("/dashboard/").status_code, 302)
        response = self.client.post(
            "/login/?portal=admin", {"username": self.user.email, "password": fresh}
        )
        self.assertRedirects(response, "/dashboard/")

    def test_restart_does_not_reapply_previous_values(self):
        first = secrets.token_urlsafe(32)
        second = secrets.token_urlsafe(32)
        self.recover(first)
        self.recover(second)
        self.user.set_password(self.original)
        self.user.save()
        self.recover(second)
        self.recover(first)
        self.assertTrue(self.user.check_password(self.original))

    def test_invalid_value_keeps_current_password(self):
        for value in ("", "too-short", " " + secrets.token_urlsafe(32), "1" * 30):
            self.recover(value)
            self.assertTrue(self.user.check_password(self.original))

    def test_no_reset_for_inactive_or_other_accounts(self):
        self.user.is_active = False
        self.user.save()
        other = User.objects.create_superuser(
            username="other", email="other@example.invalid", password=self.original, role="Admin"
        )
        self.recover(secrets.token_urlsafe(32))
        other.refresh_from_db()
        self.assertTrue(other.check_password(self.original))
        self.assertTrue(self.user.check_password(self.original))
        self.assertFalse(self.user.is_active)
