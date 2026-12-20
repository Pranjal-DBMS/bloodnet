import re
from datetime import datetime, timedelta
from unittest.mock import patch
from urllib.parse import urlsplit

from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import BloodBank, User


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class PasswordRecoveryTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(
            username="bank", email="bank@example.invalid", role="Blood_Bank", password="before"
        )
        BloodBank.objects.create(
            user=self.user, bank_name="Test", license_number="Test",
            contact_person="Test", city="Lucknow", state="UP", address="Test",
            verification_status="Approved",
        )
        self.url = reverse("password_reset")

    def request_reset(self, email):
        response = self.client.post(self.url, {"email": email})
        self.assertRedirects(response, reverse("password_reset_done"))

    def test_login_links_and_single_use(self):
        for login in (reverse("login"), reverse("login") + "?portal=admin"):
            self.assertContains(self.client.get(login), self.url)
        self.assertContains(self.client.get(self.url), 'name="email"')
        self.request_reset(self.user.email)
        self.request_reset(self.user.email.upper())
        self.assertEqual(len(mail.outbox), 1)
        link = urlsplit(re.search(r"https?://\S+", mail.outbox[0].body).group()).path
        response = self.client.get(link, follow=True)
        self.assertTrue(response.context["validlink"])
        target = response.request["PATH_INFO"]
        password = "Starlit-canyon-842!"
        response = self.client.post(target, {"new_password1": password, "new_password2": password})
        self.assertRedirects(response, reverse("password_reset_complete"))
        self.assertFalse(self.client.get(link, follow=True).context["validlink"])
        self.assertFalse(self.client.login(username=self.user.email, password="before"))
        response = self.client.post(reverse("login"), {
            "username": self.user.email, "password": password,
        })
        self.assertRedirects(response, reverse("dashboard"))

    def test_expired_link(self):
        self.request_reset(self.user.email)
        link = urlsplit(re.search(r"https?://\S+", mail.outbox[0].body).group()).path
        with patch.object(default_token_generator, "_now", return_value=datetime.now() + timedelta(hours=2)):
            self.assertFalse(self.client.get(link, follow=True).context["validlink"])

    def test_inactive_and_unknown_users(self):
        self.user.is_active = False
        self.user.save()
        self.request_reset(self.user.email)
        self.request_reset("other@example.invalid")
        self.assertEqual(len(mail.outbox), 0)

    def test_other_roles(self):
        for role in ("Admin", "Donor", "Volunteer"):
            email = f"{role.lower()}@example.invalid"
            User.objects.create_user(username=role, email=email, role=role, password="before")
            self.request_reset(email)
            self.assertEqual(mail.outbox[-1].to, [email])
