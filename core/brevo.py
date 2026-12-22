"""Transactional delivery for BloodNet's plain-text Django messages."""

import json
import logging
from http.client import HTTPException, HTTPSConnection

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

logger = logging.getLogger(__name__)


class BrevoBackend(BaseEmailBackend):
    def send_messages(self, email_messages):
        sent = 0
        for message in email_messages:
            recipients = [
                {"email": address}
                for address in message.to
                if not address.lower().endswith(".invalid")
            ]
            if not recipients:
                continue
            payload = {
                "sender": {"name": "BloodNet", "email": settings.BREVO_SENDER_EMAIL},
                "to": recipients,
                "subject": message.subject,
                "textContent": message.body,
            }
            connection = HTTPSConnection("api.brevo.com", timeout=settings.EMAIL_TIMEOUT)
            response = None
            try:
                connection.request(
                    "POST",
                    "/v3/smtp/email",
                    body=json.dumps(payload).encode(),
                    headers={"api-key": settings.BREVO_API_KEY, "Content-Type": "application/json"},
                )
                response = connection.getresponse()
                if response.status != 201:
                    raise OSError(f"Brevo returned HTTP {response.status}")
                sent += 1
            except (HTTPException, OSError) as exc:
                logger.warning("Brevo delivery failed (HTTP %s)", getattr(response, "status", "unavailable"))
                if not self.fail_silently:
                    raise OSError("Email delivery failed") from exc
            finally:
                connection.close()
        return sent
