from unittest.mock import patch

from django.test import TestCase, override_settings

from .models import User


@override_settings(SESSION_IDLE_SECONDS=900)
class IdleTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="test", email="test@example.com")
        self.client.force_login(self.user)
        self.start = self.client.session["last_activity"]

    def test_background_and_reopen(self):
        with patch("core.idle.time", return_value=self.start + 899):
            self.assertEqual(self.client.get("/session/status/").json()["seconds"], 1)
            self.assertContains(self.client.get("/"), "core/idle.js")
        with patch("core.idle.time", return_value=self.start + 900):
            self.assertRedirects(self.client.get("/"), "/login/")
            self.assertNotIn("_auth_user_id", self.client.session)

    def test_admin_expiry_before_protected_post(self):
        self.user.is_superuser = True
        self.user.save()
        with patch("core.idle.time", return_value=self.start + 901):
            response = self.client.post("/profile/", {"first_name": "changed"})
            self.assertRedirects(response, "/login/?portal=admin")
        self.user.refresh_from_db()
        self.assertFalse(self.user.first_name)

    def test_activity_extends_timeout_but_cannot_revive_expired_session(self):
        with patch("core.idle.time", return_value=self.start + 850):
            self.assertEqual(self.client.post("/session/status/").json()["seconds"], 900)
        with patch("core.idle.time", return_value=self.start + 950):
            response = self.client.get("/session/status/")
            self.assertEqual(response.json()["seconds"], 800)
            self.assertIn("no-store", response["Cache-Control"])
        with patch("core.idle.time", return_value=self.start + 1750):
            self.assertEqual(self.client.post("/session/status/").status_code, 401)
            self.assertNotIn("_auth_user_id", self.client.session)
