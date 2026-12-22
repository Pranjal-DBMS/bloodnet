import re
from unittest.mock import patch

from django.core import mail
from django.test import TestCase

from .models import AdminEmailChange, User


@patch.dict("os.environ", ADMIN_EMAIL_SETUP_KEY="a" * 32)
class AdminEmailTests(TestCase):
    url = "/account/email/"

    def setUp(self):
        self.user = User.objects.create_superuser(
            username="admin", role="Admin", email="admin@example.invalid", password="test-only"
        )
        self.client.force_login(self.user)
        self.data = dict(action="send", email="New@example.com", password="test-only", key="a" * 32)

    def code(self, index):
        return re.search(r"code is (\d{6})", mail.outbox[index].body)[1]

    def test_demo(self):
        self.assertContains(self.client.get("/profile/"), self.url)
        self.client.post(self.url, dict(self.data, key="wrong"))
        self.assertEqual(len(mail.outbox), 0)
        self.client.post(self.url, self.data)
        self.assertEqual(len(mail.outbox), 1)
        self.assertContains(self.client.get(self.url), "new@example.com")
        result = self.client.post(self.url, dict(action="verify", new=self.code(0)))
        self.assertRedirects(result, "/login/?portal=admin")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "new@example.com")
        self.assertTrue(self.user.is_superuser)
        self.assertFalse(AdminEmailChange.objects.exists())
        self.assertTrue(self.client.login(email=self.user.email, password="test-only"))

    def test_two_mailboxes(self):
        self.user.email = "first@example.com"
        self.user.save()
        self.client.post(self.url, self.data)
        self.client.post(self.url, dict(action="verify", new=self.code(0)))
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "first@example.com")
        self.client.post(self.url, dict(action="verify", new=self.code(0), old=self.code(1)))
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "new@example.com")

    def test_limit(self):
        self.client.post(self.url, self.data)
        for _ in range(5):
            self.client.post(self.url, dict(action="verify", new="wrong"))
        self.client.post(self.url, dict(action="verify", new=self.code(0)))
        self.client.post(self.url, self.data)
        self.assertEqual(len(mail.outbox), 1)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "admin@example.invalid")

    def test_expired(self):
        self.client.post(self.url, self.data)
        change = AdminEmailChange.objects.get()
        change.state["sent"] -= 601
        change.save()
        self.client.post(self.url, dict(action="verify", new=self.code(0)))
        self.assertFalse(AdminEmailChange.objects.exists())
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "admin@example.invalid")

    def test_denied(self):
        self.client.post(self.url, dict(self.data, password="wrong"))
        self.client.force_login(User.objects.create_user(username="donor", email="d@example.com"))
        self.assertEqual(self.client.post(self.url, self.data).status_code, 403)
        self.assertEqual(len(mail.outbox), 0)
