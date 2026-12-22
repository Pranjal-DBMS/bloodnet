import os
import secrets
import time
from smtplib import SMTPException

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .models import AdminEmailChange, User
from .views import context


class AddressForm(forms.Form):
    email = forms.EmailField(label="New email", max_length=254)
    password = forms.CharField(label="Current password", strip=False, widget=forms.PasswordInput)
    key = forms.CharField(label="Server setup key", widget=forms.PasswordInput)

    def clean_email(self):
        email = self.cleaned_data["email"].lower()
        if email.endswith(".invalid") or User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("Choose a different, unused mailbox.")
        return email


class CodeForm(forms.Form):
    new = forms.CharField(label="Code from new email", widget=forms.PasswordInput)
    old = forms.CharField(label="Code from current email", widget=forms.PasswordInput)


def digest(purpose, value):
    return salted_hmac("admin-email-" + purpose, value, algorithm="sha256").hexdigest()


def issue(user, email, demo, now):
    if settings.EMAIL_BACKEND.endswith(("console.EmailBackend", "dummy.EmailBackend")):
        raise OSError("Configure email delivery")
    state = dict(email=email, source=user.email, sent=now, attempts=5, auth=user.get_session_auth_hash())
    recipients = {"new": email}
    if not demo:
        recipients["old"] = user.email
    for purpose, address in recipients.items():
        code = f"{secrets.randbelow(1000000):06d}"
        state[purpose] = digest(purpose, code)
        if not send_mail(
            "BloodNet administrator email change",
            f"Your {purpose} mailbox code is {code}. It expires in 10 minutes. "
            "Do not share it. If you did not request this, secure your account.",
            None,
            [address],
        ):
            raise OSError("Delivery failed")
    return state


@sensitive_post_parameters()
@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def admin_email(request):
    try:
        return process(request)
    except IntegrityError:
        messages.error(request, "Email unavailable. Try another address.")
        return redirect("admin_email")


@transaction.atomic
def process(request):
    user = User.objects.select_for_update().get(pk=request.user.pk)
    if not user.is_active or not (user.is_superuser or user.role == "Admin"):
        raise PermissionDenied
    demo = (
        user.is_superuser and user.is_staff and user.role == "Admin"
        and user.username in ("demo_admin", "admin") and user.email == "admin@example.invalid"
    )
    now = int(time.time())
    change = AdminEmailChange.objects.filter(user=user).first()
    state = change.state if change else {}
    if state and (
        state["source"] != user.email or state["auth"] != user.get_session_auth_hash()
        or now >= state["sent"] + 600
    ):
        change.delete()
        state = {}
    action = request.POST.get("action")
    address = AddressForm(request.POST if action == "send" else None)
    codes = CodeForm(request.POST if action == "verify" else None)
    if demo:
        del codes.fields["old"]
    else:
        del address.fields["key"]

    if action == "cancel":
        if change and state:
            change.state["attempts"] = 0
            change.save()
        return redirect("admin_email")

    if action == "send" and address.is_valid():
        data = address.cleaned_data
        key = os.getenv("ADMIN_EMAIL_SETUP_KEY", "")
        if state and now < state["sent"] + 60:
            address.add_error(None, "Wait one minute before requesting another code.")
        elif not user.check_password(data["password"]):
            address.add_error("password", "Incorrect password.")
        elif demo and (len(key) < 32 or not constant_time_compare(key, data["key"])):
            address.add_error("key", "Check ADMIN_EMAIL_SETUP_KEY on the server.")
        else:
            try:
                pending = issue(user, data["email"], demo, now)
            except (OSError, SMTPException):
                address.add_error(None, "Could not send verification email. Check email settings.")
            else:
                AdminEmailChange.objects.update_or_create(user=user, defaults={"state": pending})
                return redirect("admin_email")

    if action == "verify":
        if not state or not state["attempts"]:
            messages.error(request, "Code expired or unavailable. Request a new code.")
            return redirect("admin_email")
        if codes.is_valid():
            valid = all([
                constant_time_compare(state.get(name, ""), digest(name, value))
                for name, value in codes.cleaned_data.items()
            ])
            if valid:
                if User.objects.filter(email__iexact=state["email"]).exists():
                    change.delete()
                    messages.error(request, "Email unavailable. Choose another address.")
                    return redirect("admin_email")
                user.email = state["email"]
                user.save(update_fields=["email"])
                change.delete()
                logout(request)
                messages.success(request, "Email updated. Sign in with your new email.")
                return redirect("/login/?portal=admin")
            state["attempts"] -= 1
            change.save()
            if not state["attempts"]:
                messages.error(request, "Too many attempts. Request fresh codes.")
                return redirect("admin_email")
            codes.add_error(None, "Incorrect verification code. Please try again.")

    return render(request, "core/admin_email.html", {
        **context(user),
        "title": "Change Email",
        "address": address, "codes": codes, "demo": demo,
        "pending": state if state.get("attempts") else None,
    })
