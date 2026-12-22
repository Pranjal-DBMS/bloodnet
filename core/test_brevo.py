import json
from unittest.mock import patch

from django.core.mail import send_mail
from django.test import SimpleTestCase, override_settings


@override_settings(
    EMAIL_BACKEND="core.brevo.BrevoBackend",
    BREVO_API_KEY="test-key",
    BREVO_SENDER_EMAIL="sender@example.com",
)
@patch("core.brevo.HTTPSConnection")
class BrevoTests(SimpleTestCase):
    def test_delivery(self, connection):
        client = connection.return_value
        client.getresponse.return_value.status = 201
        self.assertEqual(send_mail("Login", "Hello", None, ["user@example.com"]), 1)
        call = client.request.call_args
        self.assertEqual(call.args, ("POST", "/v3/smtp/email"))
        self.assertEqual(call.kwargs["headers"]["api-key"], "test-key")
        data = json.loads(call.kwargs["body"])
        self.assertEqual(data["sender"]["email"], "sender@example.com")
        self.assertEqual(data["textContent"], "Hello")
        self.assertEqual(data["to"], [{"email": "user@example.com"}])
        client.close.assert_called_once()

    def test_demo_skipped(self, connection):
        self.assertEqual(send_mail("Login", "Hello", None, ["admin@example.invalid"]), 0)
        connection.assert_not_called()

    def test_rejection(self, connection):
        connection.return_value.getresponse.return_value.status = 401
        with self.assertLogs("core.brevo", level="WARNING"):
            with self.assertRaises(OSError):
                send_mail("OTP", "Code", None, ["user@example.com"])
            self.assertEqual(send_mail("OTP", "Code", None, ["user@example.com"], fail_silently=True), 0)
