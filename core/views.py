import json
import math
from datetime import date, datetime, time
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.views import LoginView, PasswordChangeView, PasswordResetView
from django.core.cache import cache
from django.core.exceptions import FieldDoesNotExist, PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, models, transaction
from django.db.models import Q
from django.forms import DateInput, DateTimeInput, TimeInput, modelform_factory
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import services as s
from .analytics import get_admin_analytics
from .forms import DonationStockProcessForm, NearbyBloodBankForm, StockAdjustmentForm
from .models import (
    BloodBank,
    BloodCreditTransaction,
    BloodExchangeRequest,
    BloodRedemption,
    BloodSavingsAccount,
    BloodStock,
    BloodStockTransaction,
    CampCollaboration,
    Donation,
    DonationCamp,
    Donor,
    EmergencyBloodRequest,
    Notification,
    User,
    Volunteer,
    VolunteerParticipation,
)


class Register(UserCreationForm):
    class Meta:
        model = User
        fields = ["email", "first_name", "last_name", "mobile"]

    def save(self, commit=True):
        u = super().save(False)
        u.username = uuid4().hex
        u.email = u.email.lower()
        if commit:
            u.save()
        return u


class BloodNetAuthenticationForm(AuthenticationForm):
    def clean_username(self):

        return self.cleaned_data["username"].strip().lower()

    def confirm_login_allowed(self, user):

        super().confirm_login_allowed(user)

        portal = self.request.GET.get("portal", "") if self.request else ""

        is_admin = user.role == "Admin" or user.is_superuser

        # 1. Admin portal: only administrators allowed

        if portal == "admin":
            if not is_admin:
                raise ValidationError(
                    "Only administrators can sign in through the Admin portal.",
                    code="admin_required",
                )

        # 2. Normal portal: administrators not allowed

        elif is_admin:
            raise ValidationError(
                "Administrators must use the Admin Sign In portal.", code="admin_portal_required"
            )

        # 3. Blood bank approval validation

        if user.role == "Blood_Bank" and not user.is_superuser:
            blood_bank = BloodBank.objects.filter(user=user).first()

            if not blood_bank:
                raise ValidationError("Blood bank profile not found.")

            if blood_bank.verification_status == "Pending":
                raise ValidationError("Your account is awaiting administrator approval.")

            if blood_bank.verification_status != "Approved":
                raise ValidationError("Your blood bank account is not approved.")


class BloodNetLoginView(LoginView):
    template_name = "core/login.html"

    authentication_form = BloodNetAuthenticationForm

    def form_valid(self, form):

        response = super().form_valid(form)

        user = form.get_user()

        s.notify(
            user,
            "Successful Login - BloodNet",
            (
                f"Hello {user.first_name},\n\n"
                "You have successfully logged in to your BloodNet account.\n\n"
                "If you did not perform this login, "
                "please change your password immediately.\n\n"
                "Regards,\nTeam BloodNet"
            ),
        )

        return response


class PasswordRecoveryView(PasswordResetView):
    """Limit repeat deliveries without revealing whether an account exists."""

    def form_valid(self, form):
        from hashlib import sha256

        email = form.cleaned_data["email"].strip().casefold()
        key = "password-reset:" + sha256(email.encode()).hexdigest()
        if not cache.add(key, True, timeout=60):
            return redirect(self.get_success_url())
        return super().form_valid(form)


class BloodNetPasswordChangeView(PasswordChangeView):
    template_name = "core/form.html"

    success_url = reverse_lazy("profile")

    extra_context = {"title": "Change Password"}

    def form_valid(self, form):

        with transaction.atomic():
            response = super().form_valid(form)

            user = self.request.user

            s.notify(
                user,
                "Password Changed - BloodNet",
                (
                    f"Hello {user.first_name},\n\n"
                    "Your BloodNet account password has "
                    "been changed successfully.\n\n"
                    "If you did not make this change, "
                    "please contact the administrator immediately.\n\n"
                    "Regards,\nTeam BloodNet"
                ),
            )

        messages.success(self.request, "Password changed successfully.")

        return response


def home(request):
    return render(request, "core/home.html")


def form_for(model, fields):
    widgets = {
        f: DateInput(attrs={"type": "date"})
        for f in fields
        if isinstance(model._meta.get_field(f), models.DateField)
    }
    for f in fields:
        if isinstance(model._meta.get_field(f), models.DateTimeField):
            widgets[f] = DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M")
        elif isinstance(model._meta.get_field(f), models.TimeField):
            widgets[f] = TimeInput(attrs={"type": "time"})
    return modelform_factory(model, fields=fields, widgets=widgets)


PROFILES = {
    "Blood_Bank": (
        BloodBank,
        [
            "bank_name",
            "license_number",
            "contact_person",
            "address",
            "city",
            "state",
            "pincode",
            "latitude",
            "longitude",
        ],
    ),
    "Donor": (
        Donor,
        [
            "blood_group",
            "date_of_birth",
            "gender",
            "address",
            "city",
            "state",
            "pincode",
            "latitude",
            "longitude",
            "availability_status",
        ],
    ),
    "Volunteer": (
        Volunteer,
        ["address", "city", "state", "pincode", "latitude", "longitude", "availability_status"],
    ),
}

PROFILE_UPDATE_FIELDS = {
    "Blood_Bank": [
        "bank_name",
        "contact_person",
        "address",
        "city",
        "state",
        "pincode",
        "latitude",
        "longitude",
    ],
    "Donor": [
        "blood_group",
        "date_of_birth",
        "gender",
        "address",
        "city",
        "state",
        "pincode",
        "latitude",
        "longitude",
        "availability_status",
    ],
    "Volunteer": [
        "address",
        "city",
        "state",
        "pincode",
        "latitude",
        "longitude",
        "availability_status",
    ],
}


def register(request, role):

    if role not in PROFILES:
        raise PermissionDenied

    model, fields = PROFILES[role]

    f = Register(request.POST or None)
    p = form_for(model, fields)(request.POST or None)

    if request.method == "POST" and f.is_valid() and p.is_valid():
        try:
            with transaction.atomic():
                u = f.save(False)
                u.role = role
                u.save()

                obj = p.save(False)
                obj.user = u
                obj.save()

                if role == "Donor":
                    BloodSavingsAccount.objects.create(
                        donor=obj, account_number="BN-" + uuid4().hex[:16].upper()
                    )

                # Registration notification

                if role == "Blood_Bank":
                    notification_message = (
                        f"Hello {u.first_name},\n\n"
                        "Your BloodNet blood bank registration "
                        "has been submitted successfully.\n\n"
                        "Your account is currently pending "
                        "administrator approval.\n"
                        "You can log in after approval.\n\n"
                        "Regards,\nTeam BloodNet"
                    )

                else:
                    notification_message = (
                        f"Hello {u.first_name},\n\n"
                        "Welcome to BloodNet!\n\n"
                        "Your account has been created successfully.\n"
                        f"Registered role: {role}\n"
                        f"Registered email: {u.email}\n\n"
                        "You can now log in to your account.\n\n"
                        "Regards,\nTeam BloodNet"
                    )

                s.notify(u, "Welcome to BloodNet", notification_message)

            if role == "Blood_Bank":
                messages.success(
                    request, "Registration successful. Please wait for admin approval."
                )

            else:
                messages.success(request, "Registration successful. You can now log in.")

            return redirect("login")

        except IntegrityError:
            f.add_error(None, "Email or license already registered.")

    return render(
        request,
        "core/register.html",
        {
            "title": "Register " + role.replace("_", " "),
            "form": f,
            "extra": p,
            "registration_role": role,
            "role_label": role.replace("_", " "),
            "location_fields": ["address", "city", "state", "pincode", "latitude", "longitude"],
        },
    )


def role(u):
    return "Admin" if u.is_superuser else u.role


def bank(u):
    b = get_object_or_404(BloodBank, user=u)
    if b.verification_status != "Approved":
        raise PermissionDenied("Awaiting administrator approval")
    return b


def donor(u):
    return get_object_or_404(Donor, user=u)


def approved():
    return BloodBank.objects.filter(verification_status="Approved", user__is_active=True)


CONFIG = {
    "banks": (
        BloodBank,
        ["bank_name", "city", "state", "verification_status", "user"],
        ["bank_name", "city", "verification_status"],
    ),
    "donors": (
        Donor,
        ["user", "blood_group", "city", "availability_status"],
        ["blood_group", "city"],
    ),
    "volunteers": (Volunteer, ["user", "city", "availability_status"], ["city"]),
    "stock": (
        BloodStock,
        ["blood_bank", "blood_group", "blood_component", "available_units", "updated_date"],
        ["blood_group", "blood_component", "blood_bank__bank_name"],
    ),
    "stock-history": (
        BloodStockTransaction,
        ["blood_bank", "blood_stock", "transaction_type", "units", "transaction_date"],
        ["transaction_type"],
    ),
    "donations": (
        Donation,
        [
            "donor",
            "blood_bank",
            "donation_date",
            "blood_group",
            "donated_units",
            "verification_status",
        ],
        ["verification_status", "blood_group"],
    ),
    "accounts": (
        BloodSavingsAccount,
        [
            "donor",
            "account_number",
            "total_credits",
            "redeemed_credits",
            "reserved_credits",
            "available_credits",
        ],
        ["account_number"],
    ),
    "credits": (
        BloodCreditTransaction,
        ["account", "transaction_type", "credits", "transaction_date"],
        ["transaction_type"],
    ),
    "redemptions": (
        BloodRedemption,
        [
            "recipient_name",
            "hospital_name",
            "blood_bank",
            "blood_group",
            "blood_component",
            "required_units",
            "status",
        ],
        ["status", "blood_group"],
    ),
    "emergencies": (
        EmergencyBloodRequest,
        [
            "patient_name",
            "hospital_name",
            "city",
            "blood_group",
            "blood_component",
            "required_units",
            "urgency_level",
            "required_datetime",
            "assigned_blood_bank",
            "status",
        ],
        ["city", "blood_group", "blood_component", "status"],
    ),
    "exchanges": (
        BloodExchangeRequest,
        [
            "requesting_bank",
            "receiving_bank",
            "required_blood_group",
            "required_component",
            "required_units",
            "offered_blood_group",
            "offered_component",
            "offered_units",
            "status",
        ],
        ["status"],
    ),
    "camps": (
        DonationCamp,
        [
            "camp_name",
            "city",
            "address",
            "camp_date",
            "start_time",
            "end_time",
            "collaboration_enabled",
            "status",
        ],
        ["city", "status"],
    ),
    "collaborations": (CampCollaboration, ["camp", "blood_bank", "status"], ["status"]),
    "participations": (VolunteerParticipation, ["camp", "volunteer", "status"], ["status"]),
    "notifications": (Notification, ["title", "message", "created_date", "is_read"], ["title"]),
}

FILTER_CONFIG = {
    "banks": ["city", "state", "verification_status"],
    "donors": ["blood_group", "city", "availability_status"],
    "volunteers": ["city", "availability_status"],
    "stock": ["blood_bank", "blood_group", "blood_component"],
    "stock-history": ["transaction_type"],
    "donations": ["donor", "camp", "blood_group", "verification_status"],
    "accounts": [],
    "credits": ["transaction_type"],
    "redemptions": ["blood_group", "blood_component", "status"],
    "emergencies": ["blood_group", "blood_component", "city", "urgency_level", "status"],
    "exchanges": [
        "required_blood_group",
        "required_component",
        "offered_blood_group",
        "offered_component",
        "status",
    ],
    "camps": ["city", "collaboration_enabled", "status"],
    "collaborations": ["status"],
    "participations": ["status"],
}

SORT_CONFIG = {
    "banks": ["bank_name", "city", "state"],
    "donors": ["blood_group", "city"],
    "volunteers": ["city"],
    "stock": ["available_units", "updated_date", "blood_group"],
    "stock-history": ["transaction_date", "units"],
    "donations": ["donation_date", "donated_units"],
    "accounts": ["total_credits", "redeemed_credits", "reserved_credits"],
    "credits": ["transaction_date", "credits"],
    "redemptions": ["required_units", "hospital_name"],
    "emergencies": ["required_datetime", "required_units", "city"],
    "exchanges": ["required_units", "offered_units"],
    "camps": ["camp_date", "camp_name", "city"],
    "collaborations": ["status"],
    "participations": ["status"],
}

DATE_FILTER_CONFIG = {
    "stock": "updated_date",
    "stock-history": "transaction_date",
    "donations": "donation_date",
    "credits": "transaction_date",
    "emergencies": "required_datetime",
    "camps": "camp_date",
}

EXTRA_SEARCH_CONFIG = {
    "banks": ["state", "address"],
    "donors": ["user__first_name", "user__last_name"],
    "volunteers": ["user__first_name", "user__last_name"],
    "donations": ["blood_bank__bank_name"],
    "redemptions": [
        "authorization_reference",
        "recipient_name",
        "hospital_name",
        "blood_component",
        "blood_bank__bank_name",
    ],
    "emergencies": ["patient_name", "hospital_name", "urgency_level"],
    "exchanges": [
        "requesting_bank__bank_name",
        "receiving_bank__bank_name",
        "required_blood_group",
        "offered_blood_group",
    ],
    "camps": ["camp_name", "address"],
    "collaborations": ["camp__camp_name", "blood_bank__bank_name"],
    "participations": ["camp__camp_name"],
}

DETAIL_CONFIG = {
    "banks": [
        "bank_name",
        "contact_person",
        "address",
        "city",
        "state",
        "pincode",
        "verification_status",
    ],
    "donors": ["user", "blood_group", "city", "state", "last_donation_date", "availability_status"],
    "volunteers": ["user", "city", "state", "availability_status"],
    "stock": ["blood_bank", "blood_group", "blood_component", "available_units", "updated_date"],
    "stock-history": [
        "blood_bank",
        "blood_stock",
        "transaction_type",
        "units",
        "reference_id",
        "transaction_date",
        "remarks",
    ],
    "donations": [
        "donor",
        "blood_bank",
        "camp",
        "donation_date",
        "blood_group",
        "donated_units",
        "verification_status",
        "verified_date",
    ],
    "accounts": [
        "donor",
        "account_number",
        "total_credits",
        "redeemed_credits",
        "reserved_credits",
        "available_credits",
        "created_date",
    ],
    "credits": [
        "account",
        "donation",
        "redemption",
        "transaction_type",
        "credits",
        "transaction_date",
        "remarks",
    ],
    "redemptions": [
        "recipient_name",
        "hospital_name",
        "blood_bank",
        "blood_group",
        "blood_component",
        "required_units",
        "credits_used",
        "request_date",
        "status",
        "issued_date",
    ],
    "emergencies": [
        "hospital_name",
        "city",
        "blood_group",
        "blood_component",
        "required_units",
        "urgency_level",
        "required_datetime",
        "assigned_blood_bank",
        "request_date",
        "status",
        "accepted_date",
        "fulfilled_date",
        "physical_fulfilment_confirmed",
        "processed_date",
    ],
    "exchanges": [
        "requesting_bank",
        "receiving_bank",
        "required_blood_group",
        "required_component",
        "required_units",
        "offered_blood_group",
        "offered_component",
        "offered_units",
        "request_date",
        "status",
        "approved_by",
        "approved_date",
        "transit_by",
        "transit_date",
        "requester_confirmed",
        "requester_confirmed_date",
        "receiver_confirmed",
        "receiver_confirmed_date",
        "completed_date",
        "rejection_reason",
        "cancellation_reason",
        "processed_by",
        "processed_date",
    ],
    "camps": [
        "camp_name",
        "description",
        "address",
        "city",
        "state",
        "pincode",
        "latitude",
        "longitude",
        "camp_date",
        "start_time",
        "end_time",
        "collaboration_enabled",
    ],
    "collaborations": [
        "camp",
        "blood_bank",
        "request_date",
        "status",
        "approval_date",
        "approved_by",
        "participated_date",
        "rejection_reason",
        "processed_by",
        "processed_date",
    ],
    "participations": [
        "camp",
        "volunteer",
        "request_date",
        "status",
        "approval_date",
        "approved_by",
        "participated_date",
        "rejection_reason",
        "processed_by",
        "processed_date",
    ],
}

DETAIL_PRIVATE_FIELDS = {
    "Admin": {
        "banks": ["license_number"],
        "donations": ["verified_by"],
        "emergencies": [
            "patient_name",
            "location",
            "accepted_by",
            "fulfilled_by",
            "fulfilment_remarks",
            "rejection_reason",
            "processed_by",
        ],
        "camps": ["created_by"],
    },
    "Blood_Bank": {"donations": ["verified_by"], "redemptions": ["medical_checks"]},
    "Donor": {
        "redemptions": ["medical_checks"],
        "emergencies": ["patient_name", "location", "fulfilment_remarks", "rejection_reason"],
    },
    "Volunteer": {},
}

NAV = {
    "Admin": list(CONFIG),
    "Blood_Bank": [
        "stock",
        "stock-history",
        "donations",
        "redemptions",
        "emergencies",
        "exchanges",
        "camps",
        "collaborations",
        "banks",
        "notifications",
    ],
    "Donor": [
        "donations",
        "accounts",
        "credits",
        "redemptions",
        "emergencies",
        "banks",
        "stock",
        "camps",
        "notifications",
    ],
    "Volunteer": ["camps", "participations", "notifications"],
}


def scoped(u, k):
    r = role(u)
    if k not in NAV[r]:
        raise PermissionDenied
    q = CONFIG[k][0].objects.all()
    if k == "notifications":
        return q.filter(user=u)
    if r == "Admin":
        return q
    if r == "Blood_Bank":
        b = bank(u)
        filters = {
            "stock-history": Q(blood_bank=b),
            "stock": Q(blood_bank=b),
            "donations": Q(blood_bank=b),
            "redemptions": Q(blood_bank=b),
            "emergencies": Q(assigned_blood_bank=b)
            | (Q(status="Pending", city__iexact=b.city) & ~Q(declined_banks=b)),
            "exchanges": Q(requesting_bank=b) | Q(receiving_bank=b),
            "collaborations": Q(blood_bank=b),
            "camps": Q(status="Upcoming"),
        }
        if k in filters:
            return q.filter(filters[k])
    if r == "Donor":
        d = donor(u)
        filters = {
            "donations": Q(donor=d),
            "accounts": Q(donor=d),
            "credits": Q(account__donor=d),
            "redemptions": Q(account__donor=d),
            "emergencies": Q(requester=u),
            "camps": Q(status="Upcoming"),
        }
        if k in filters:
            return q.filter(filters[k])
    if r == "Volunteer":
        return q.filter(volunteer__user=u) if k == "participations" else q.filter(status="Upcoming")
    if k == "banks":
        return approved()
    if k == "stock":
        return q.filter(blood_bank__in=approved())
    raise PermissionDenied


def context(u):
    return {"nav": NAV[role(u)], "role": role(u)}


@login_required
def dashboard(request):

    u = request.user

    s.expire_emergency_requests()

    r = role(u)

    c = context(u)

    # 1. Existing role-based statistics

    c["stats"] = [
        (k.replace("-", " ").title(), scoped(u, k).count(), k)
        for k in c["nav"]
        if k != "notifications"
    ]

    # 2. Existing stock monitoring

    if r in ["Admin", "Blood_Bank"]:
        stock_queryset = scoped(u, "stock")

        if r == "Blood_Bank":
            stock_queryset = stock_queryset.filter(blood_bank=bank(u))

        c["stock_summary"] = s.get_stock_summary(stock_queryset)

        c["stock_threshold"] = settings.BLOOD_LOW_STOCK_THRESHOLD

    # 3. Admin-only analytics

    if r == "Admin":
        c["analytics"] = get_admin_analytics(u)

    # 4. Render dashboard

    return render(request, "core/dashboard.html", c)


def actions(u, k, o):
    r = role(u)
    st = getattr(o, "status", "")
    out = []
    if r == "Admin":
        if k == "banks":
            out = ["Approve", "Reject", "Toggle active"]
        if k in ["donors", "volunteers"]:
            out = ["Toggle active"]
        if k == "camps" and st == "Upcoming":
            start, end = s.camp_schedule(o)

            if timezone.now() < start:
                out = ["Cancel"]

            elif timezone.now() >= end:
                out = ["Complete"]

            else:
                out = []
        if k in ["collaborations", "participations"]:
            if st == "Pending":
                if s.camp_registration_open(o.camp):
                    out = ["Approve", "Reject", "Cancel"]

                else:
                    out = ["Reject"]

            elif st == "Approved":
                start, end = s.camp_schedule(o.camp)

                if o.camp.status == "Upcoming" and timezone.now() < start:
                    out = ["Cancel"]

                elif o.camp.status in ["Upcoming", "Completed"] and timezone.now() >= start:
                    out = ["Participated"]

    if r == "Blood_Bank":
        b = bank(u)
        if k == "donations" and o.verification_status == "Pending":
            out = ["Verify", "Reject"]
        if k == "redemptions" and st == "Pending_Issuance":
            out = ["Issued", "Rejected"]
        if k == "emergencies":
            out = (
                ["Accepted", "Decline"]
                if st == "Pending"
                else ["Fulfilled", "Rejected"]
                if st == "Accepted" and o.assigned_blood_bank_id == b.pk
                else []
            )
        if k == "exchanges":
            if st == "Pending":
                if o.receiving_bank_id == b.pk:
                    out = ["Approved", "Rejected"]

                elif o.requesting_bank_id == b.pk:
                    out = ["Cancelled"]

            elif st == "Approved":
                out = ["In_Transit", "Cancelled"]

            elif st == "In_Transit":
                if o.requesting_bank_id == b.pk and not o.requester_confirmed:
                    out = ["Confirm"]

                elif o.receiving_bank_id == b.pk and not o.receiver_confirmed:
                    out = ["Confirm"]

                else:
                    out = []
        if k == "camps":
            if (
                s.camp_registration_open(o)
                and o.collaboration_enabled
                and not CampCollaboration.objects.filter(camp=o, blood_bank=b).exists()
            ):
                out = ["Collaborate"]

        if k == "collaborations":
            if (
                o.blood_bank_id == b.pk
                and st in ["Pending", "Approved"]
                and s.camp_registration_open(o.camp)
            ):
                out = ["Cancel"]
    if r == "Donor" and (
        (k == "redemptions" and st == "Pending_Issuance")
        or (k == "emergencies" and st in ["Pending", "Accepted"])
    ):
        out = ["Cancelled"]
    if r == "Volunteer" and k == "camps":
        if (
            s.camp_registration_open(o)
            and not VolunteerParticipation.objects.filter(camp=o, volunteer__user=u).exists()
        ):
            out = ["Participate"]

    if r == "Volunteer" and k == "participations":
        if (
            o.volunteer.user_id == u.pk
            and st in ["Pending", "Approved"]
            and s.camp_registration_open(o.camp)
        ):
            out = ["Cancel"]
    if k == "notifications" and not o.is_read:
        out = ["Read"]
    return out


CREATE = {
    "Admin": ["camps"],
    "Blood_Bank": ["stock", "exchanges", "donations"],
    "Donor": ["donations", "redemptions", "emergencies"],
    "Volunteer": [],
}


@login_required
def listing(request, k):

    if k == "notifications":
        return redirect("notifications")

    u = request.user

    # 1. Role-based authorized records

    base_queryset = scoped(u, k)

    if k == "emergencies":
        s.expire_emergency_requests()

    queryset = base_queryset

    model, fields, search_fields = CONFIG[k]

    if k == "emergencies" and role(u) == "Blood_Bank":
        fields = [field for field in fields if field != "patient_name"]

    # 2. Search

    term = request.GET.get("q", "").strip()[:200]

    all_search_fields = search_fields + EXTRA_SEARCH_CONFIG.get(k, [])

    if k == "emergencies" and role(u) == "Blood_Bank":
        all_search_fields = [field for field in all_search_fields if field != "patient_name"]

    if term and all_search_fields:
        search_query = Q()

        for field in all_search_fields:
            search_query |= Q(**{field + "__icontains": term})

        queryset = queryset.filter(search_query)

    # 3. Dynamic categorical filters

    filter_options = []

    for field in FILTER_CONFIG.get(k, []):
        selected_value = request.GET.get(field, "").strip()

        model_field = model._meta.get_field(field)

        # Use model choices when available

        if field == "collaboration_enabled":
            options = [dict(value="True", label="Yes"), dict(value="False", label="No")]
        elif model_field.is_relation:
            if field == "donor" and role(u) != "Admin":
                continue
            related = model_field.related_model.objects.filter(
                pk__in=base_queryset.values(field)
            ).order_by("pk")
            if field == "donor":
                related = related.select_related("user")
            options = [{"value": str(item.pk), "label": f"{item} (#{item.pk})"} for item in related]
        elif model_field.choices:
            options = [
                {"value": str(value), "label": label}
                for value, label in model_field.flatchoices
                if value not in (None, "")
            ]

        else:
            values = base_queryset.order_by(field).values_list(field, flat=True).distinct()

            options = [
                {"value": str(value), "label": str(value)}
                for value in values
                if value not in (None, "")
            ]

        allowed_values = {option["value"] for option in options}

        if selected_value in allowed_values:
            queryset = queryset.filter(**{field: selected_value})

        else:
            selected_value = ""

        filter_options.append(
            {
                "name": field,
                "label": field.replace("_", " ").title(),
                "options": options,
                "selected": selected_value,
            }
        )

    if k == "exchanges" and role(u) == "Blood_Bank":
        direction = request.GET.get("direction", "")
        sides = {"incoming": "receiving_bank", "outgoing": "requesting_bank"}
        if direction in sides:
            queryset = queryset.filter(**{sides[direction]: bank(u)})
        filter_options.append(
            dict(
                name="direction",
                label="Direction",
                selected=direction,
                options=[dict(value=d, label=d.title()) for d in sides],
            )
        )

    # 4. Date range filtering

    date_field = DATE_FILTER_CONFIG.get(k)

    from_date = request.GET.get("from_date", "")

    to_date = request.GET.get("to_date", "")

    filter_error = ""

    if date_field:
        try:
            start_date = parse_date(from_date) if from_date else None

            end_date = parse_date(to_date) if to_date else None

            if (from_date and start_date is None) or (to_date and end_date is None):
                raise ValueError("Invalid date")

            if start_date and end_date and start_date > end_date:
                raise ValueError("From date cannot be after to date.")

            model_date_field = model._meta.get_field(date_field)

            lookup_field = date_field

            if isinstance(model_date_field, models.DateTimeField):
                lookup_field += "__date"

            if start_date:
                queryset = queryset.filter(**{lookup_field + "__gte": start_date})

            if end_date:
                queryset = queryset.filter(**{lookup_field + "__lte": end_date})

        except (ValueError, TypeError):
            filter_error = "Please select a valid date range."

    # 5. Minimum available blood units

    min_units = request.GET.get("min_units", "")

    if k == "stock" and min_units:
        try:
            units = int(min_units)

            if not 0 <= units <= 2147483647:
                raise ValueError

            queryset = queryset.filter(available_units__gte=units)

        except ValueError:
            filter_error = "Minimum units must be a valid non-negative integer."

    # Stock status filtering and summary

    stock_summary = None

    stock_status = ""

    stock_threshold = settings.BLOOD_LOW_STOCK_THRESHOLD

    if k == "stock":
        stock_summary = s.get_stock_summary(base_queryset)

        stock_status = request.GET.get("stock_status", "")

        if stock_status == "sufficient":
            queryset = queryset.filter(available_units__gte=stock_threshold)

        elif stock_status == "low":
            queryset = queryset.filter(available_units__gt=0, available_units__lt=stock_threshold)

        elif stock_status == "out_of_stock":
            queryset = queryset.filter(available_units=0)

        else:
            stock_status = ""

        filter_options.append(
            {
                "name": "stock_status",
                "label": "Stock Status",
                "selected": stock_status,
                "options": [
                    {"value": "sufficient", "label": "Sufficient Stock"},
                    {"value": "low", "label": "Low Stock"},
                    {"value": "out_of_stock", "label": "Out of Stock"},
                ],
            }
        )

    # 6. Sorting options

    sort_options = [
        {"value": "-pk", "label": "Latest Record First"},
        {"value": "pk", "label": "Oldest Record First"},
    ]

    for field in SORT_CONFIG.get(k, []):
        label = field.replace("_", " ").title()

        sort_options.extend(
            [
                {"value": field, "label": f"{label} - Ascending"},
                {"value": "-" + field, "label": f"{label} - Descending"},
            ]
        )

    selected_sort = request.GET.get("sort", "-pk")

    allowed_sort_fields = {option["value"] for option in sort_options}

    if selected_sort not in allowed_sort_fields:
        selected_sort = "-pk"

    if selected_sort in ["pk", "-pk"]:
        queryset = queryset.order_by(selected_sort)

    else:
        queryset = queryset.order_by(selected_sort, "-pk")

    # 7. Pagination

    try:
        page_size = int(request.GET.get("page_size", 10))

    except (ValueError, TypeError):
        page_size = 10

    if page_size not in [10, 25, 50]:
        page_size = 10

    paginator = Paginator(queryset, page_size)

    page_obj = paginator.get_page(request.GET.get("page"))

    # Preserve filters during pagination

    query_params = request.GET.copy()

    query_params.pop("page", None)

    pagination_query = query_params.urlencode()

    # 8. Prepare table records

    rows = []

    for obj in page_obj:
        rows.append(
            {
                "id": obj.pk,
                "values": [getattr(obj, field) for field in fields],
                "actions": actions(u, k, obj),
                "receipt": (k == "donations" and bool(obj.receipt_file)),
                "coords": ([obj.latitude, obj.longitude] if k in ("banks", "camps") else None),
                "stock_status": (obj.stock_status if k == "stock" else ""),
                "stock_status_label": (obj.stock_status_label if k == "stock" else ""),
            }
        )

    # 9. Template context

    c = context(u)

    c.update(
        k=k,
        title=k.replace("-", " ").title(),
        headers=[field.replace("_", " ").title() for field in fields],
        rows=rows,
        can_create=k in CREATE[role(u)],
        search_term=term,
        filter_options=filter_options,
        sort_options=sort_options,
        selected_sort=selected_sort,
        page_obj=page_obj,
        page_size=page_size,
        page_sizes=[10, 25, 50],
        total_records=paginator.count,
        pagination_query=pagination_query,
        has_date_filter=bool(date_field),
        from_date=from_date,
        to_date=to_date,
        min_units=min_units,
        filter_error=filter_error,
        stock_summary=stock_summary,
        stock_status=stock_status,
        stock_threshold=stock_threshold,
    )

    return render(request, "core/list.html", c)


@login_required
@require_POST
@login_required
@require_POST
def act(request, k, pk):

    u = request.user

    a = request.POST.get("action")

    o = get_object_or_404(scoped(u, k), pk=pk)

    if a not in actions(u, k, o):
        raise PermissionDenied

    try:
        with transaction.atomic():
            # Lock parent camp first

            if k in ["collaborations", "participations"]:
                DonationCamp.objects.select_for_update().get(pk=o.camp_id)

            # Lock the authorized record

            o = get_object_or_404(scoped(u, k).select_for_update(), pk=pk)

            if a not in actions(u, k, o):
                raise ValidationError("Already processed or action unavailable.")

            r = role(u)

            # 1. Notifications

            if k == "notifications":
                o.is_read = True

                o.save(update_fields=["is_read"])

            # 2. Admin actions

            elif r == "Admin":
                if a == "Toggle active":
                    o.user.is_active = not o.user.is_active

                    o.user.save(update_fields=["is_active"])

                elif k == "banks":
                    o.verification_status = "Approved" if a == "Approve" else "Rejected"

                    o.save(update_fields=["verification_status"])

                    s.notify(
                        o.user,
                        "Registration " + o.verification_status,
                        "Your registration was reviewed.",
                    )

                # Correct placement of camp status service

                elif k == "camps":
                    s.update_camp_status(camp=o, action=a, actor=u)

                # Collaboration and participation management

                # Collaboration and participation management

                elif k in ["collaborations", "participations"]:
                    s.manage_camp_participation(
                        record=o,
                        actor=u,
                        action=a,
                        rejection_reason=request.POST.get("rejection_reason", ""),
                    )

                else:
                    raise PermissionDenied

            # 3. Donation verification

            elif k == "donations":
                s.verify(
                    o, u, a == "Verify", rejection_reason=request.POST.get("rejection_reason", "")
                )

            # 4. Blood credit redemption

            elif k == "redemptions":
                s.redeem(
                    r=o,
                    actor=u,
                    action=a,
                    checks=request.POST.get("checks", ""),
                    physical_issuance_confirmed=(
                        request.POST.get("physical_issuance_confirmed") == "yes"
                    ),
                    rejection_reason=request.POST.get("rejection_reason", ""),
                )

            # 5. Emergency blood requests

            elif k == "emergencies":
                s.emergency(
                    r=o,
                    actor=u,
                    action=a,
                    physical_fulfilment_confirmed=(
                        request.POST.get("physical_fulfilment_confirmed") == "yes"
                    ),
                    fulfilment_remarks=request.POST.get("fulfilment_remarks", ""),
                    rejection_reason=request.POST.get("rejection_reason", ""),
                )

            # 6. Blood exchange requests

            elif k == "exchanges":
                s.exchange(
                    r=o,
                    actor=u,
                    action=a,
                    physical_exchange_confirmed=(
                        request.POST.get("physical_exchange_confirmed") == "yes"
                    ),
                    rejection_reason=request.POST.get("rejection_reason", ""),
                    cancellation_reason=request.POST.get("cancellation_reason", ""),
                )

            # 7. Camp collaboration and participation

            elif k == "camps":
                s.request_camp_participation(camp=o, actor=u, action=a)

            elif k in ["collaborations", "participations"]:
                s.manage_camp_participation(record=o, actor=u, action=a)

            else:
                raise PermissionDenied

        messages.success(request, "Update saved.")

    except (ValidationError, IntegrityError) as e:
        messages.error(request, str(e))

    return redirect("listing", k=k)


FIELDS = {
    "stock": ["blood_group", "blood_component", "available_units"],
    "donations": [
        "blood_bank",
        "donation_reference",
        "donation_date",
        "blood_group",
        "donated_units",
        "receipt_file",
    ],
    "redemptions": [
        "blood_bank",
        "recipient_name",
        "hospital_name",
        "blood_group",
        "blood_component",
        "required_units",
    ],
    "emergencies": [
        "patient_name",
        "hospital_name",
        "blood_group",
        "blood_component",
        "required_units",
        "callback_number",
        "location",
        "city",
        "urgency_level",
        "required_datetime",
    ],
    "exchanges": [
        "receiving_bank",
        "required_blood_group",
        "required_component",
        "required_units",
        "offered_blood_group",
        "offered_component",
        "offered_units",
    ],
    "camps": [
        "camp_name",
        "description",
        "address",
        "city",
        "state",
        "pincode",
        "latitude",
        "longitude",
        "camp_date",
        "start_time",
        "end_time",
        "collaboration_enabled",
    ],
}


@login_required
def create(request, k):

    u = request.user

    r = role(u)

    if k not in CREATE[r]:
        raise PermissionDenied

    model = CONFIG[k][0]

    fields = FIELDS[k]

    # Blood Bank donation form

    if k == "donations" and r == "Blood_Bank":
        fields = [
            "donor",
            "camp",
            "donation_reference",
            "donation_date",
            "blood_group",
            "donated_units",
        ]

    form_class = StockAdjustmentForm if k == "stock" else form_for(model, fields)
    f = form_class(
        request.POST if request.method == "POST" else None,
        request.FILES if request.method == "POST" else None,
    )

    stock_choices = None
    if k in ("redemptions", "exchanges"):
        if r == "Blood_Bank":
            bank(u)
        stock_choices = list(
            BloodStock.objects.filter(
                blood_bank__in=approved().exclude(user=u), available_units__gt=0
            ).values_list("blood_bank_id", "blood_group", "blood_component", "available_units")
        )
        if k == "redemptions":
            f.order_fields(
                [
                    "recipient_name",
                    "hospital_name",
                    "blood_group",
                    "blood_component",
                    "required_units",
                    "blood_bank",
                ]
            )
        else:
            f.order_fields(
                ["required_blood_group", "required_component", "required_units", "receiving_bank"]
            )

    # Approved Blood Banks only

    for name in ["blood_bank", "receiving_bank"]:
        if name in f.fields:
            f.fields[name].queryset = approved().exclude(user=u).order_by("city", "bank_name")
            f.fields[name].label_from_instance = lambda item: f"{item.bank_name} - {item.city}"

    # Active donors only

    if "donor" in f.fields:
        f.fields["donor"].queryset = Donor.objects.filter(user__is_active=True)

    # Approved camp collaborations only

    if "camp" in f.fields:
        now = timezone.localtime()

        f.fields["camp"].queryset = (
            DonationCamp.objects.filter(
                campcollaboration__blood_bank=bank(u),
                campcollaboration__status__in=["Approved", "Participated"],
                status__in=["Upcoming", "Completed"],
            )
            .filter(
                Q(camp_date__lt=now.date()) | Q(camp_date=now.date(), start_time__lte=now.time())
            )
            .distinct()
            .order_by("-camp_date")
        )

    # Donation reference is mandatory

    if "donation_reference" in f.fields:
        f.fields["donation_reference"].required = True

        f.fields[
            "donation_reference"
        ].help_text = (
            "Enter the original donation receipt or collection reference issued by the blood bank."
        )

    # Donor receipt is mandatory

    if k == "donations" and r == "Donor":
        f.fields["receipt_file"].required = True

    if request.method == "POST" and f.is_valid():
        try:
            with transaction.atomic():
                o = f.save(commit=False)

                # 1. Stock management

                if k == "stock":
                    s.require(o.available_units > 0, "Enter positive units")

                    s.change(
                        bank(u),
                        o.blood_group,
                        o.blood_component,
                        -o.available_units
                        if f.cleaned_data["operation"] == "remove"
                        else o.available_units,
                        "Adjustment",
                        remarks=f.cleaned_data["reason"],
                    )

                # 2. Donation creation

                elif k == "donations":
                    if r == "Donor":
                        o.donor = donor(u)

                    elif r == "Blood_Bank":
                        o.blood_bank = bank(u)

                    s.create_donation(o, u)

                # 3. Blood redemption

                elif k == "redemptions":
                    o.account = BloodSavingsAccount.objects.get(donor=donor(u))

                    s.reserve(r=o, actor=u)

                # 4. Emergency blood request

                elif k == "emergencies":
                    s.create_emergency_request(r=o, actor=u)

                # 5. Blood exchange request

                elif k == "exchanges":
                    s.create_exchange_request(r=o, actor=u)

                # 6. Camp creation

                elif k == "camps":
                    s.require(o.end_time > o.start_time, "End time must be after start time.")

                    start, end = s.camp_schedule(o)

                    s.require(start > timezone.now(), "Camp start time must be in the future.")

                    o.created_by = u

                    o.save()

            messages.success(request, "Saved successfully.")

            return redirect("listing", k=k)

        except ValidationError as e:
            f.add_error(None, e)

        except IntegrityError:
            f.add_error(None, "Unable to save record. A duplicate or conflicting record may exist.")

    return render(
        request,
        "core/form.html",
        dict(
            context(u),
            form=f,
            stock_choices=stock_choices,
            title={
                "stock": "Adjust stock",
                "redemptions": "Withdraw blood credits",
                "exchanges": "Request a stock exchange",
                "emergencies": "Request emergency blood",
            }.get(k, "New " + k),
        ),
    )


@login_required
def profile(request):

    u = request.user
    r = role(u)

    post_data = request.POST if request.method == "POST" else None

    # Common user details

    UserProfileForm = modelform_factory(User, fields=["first_name", "last_name", "mobile"])

    user_form = UserProfileForm(post_data, instance=u)

    profile_form = None

    # Role-specific profile

    if r in PROFILES:
        model, _ = PROFILES[r]

        fields = PROFILE_UPDATE_FIELDS[r]

        obj = get_object_or_404(model, user=u)

        ProfileForm = form_for(model, fields)

        profile_form = ProfileForm(post_data, instance=obj)

    # Handle profile update

    if request.method == "POST":
        user_valid = user_form.is_valid()

        profile_valid = profile_form.is_valid() if profile_form is not None else True

        if user_valid and profile_valid:
            try:
                with transaction.atomic():
                    user_form.save()

                    if profile_form is not None:
                        profile_form.save()

                    s.notify(
                        u,
                        "Profile Updated - BloodNet",
                        (
                            f"Hello {u.first_name},\n\n"
                            "Your BloodNet profile has been "
                            "updated successfully.\n\n"
                            "Regards,\nTeam BloodNet"
                        ),
                    )

                messages.success(request, "Profile updated successfully.")

                return redirect("profile")

            except IntegrityError:
                user_form.add_error(None, "Unable to update profile. Please try again.")

    return render(
        request,
        "core/profile.html",
        dict(context(u), form=user_form, extra=profile_form, title="My Profile"),
    )


@login_required
def receipt(request, pk):
    o = get_object_or_404(scoped(request.user, "donations"), pk=pk)
    return FileResponse(o.receipt_file.open("rb"), as_attachment=True)


@require_GET
def reverse_geocode(request):

    try:
        latitude = float(request.GET.get("lat", ""))
        longitude = float(request.GET.get("lon", ""))

        if not (
            math.isfinite(latitude)
            and math.isfinite(longitude)
            and -90 <= latitude <= 90
            and -180 <= longitude <= 180
        ):
            raise ValueError

    except (ValueError, TypeError):
        return JsonResponse(
            {"success": False, "message": "Invalid location coordinates."}, status=400
        )

    cache_key = f"geocode:{latitude:.5f}:{longitude:.5f}"

    cached_data = cache.get(cache_key)

    if cached_data is not None:
        return JsonResponse(cached_data)

    # Limit requests to the public geocoding service
    if not cache.add("nominatim_request_lock", True, timeout=2):
        return JsonResponse(
            {"success": False, "message": "Location service is busy. Please try again."}, status=429
        )

    params = urlencode(
        {
            "lat": latitude,
            "lon": longitude,
            "format": "jsonv2",
            "addressdetails": 1,
            "zoom": 18,
            "accept-language": "en",
        }
    )

    url = settings.GEOCODING_URL + "/reverse?" + params

    try:
        api_request = Request(
            url,
            headers={
                "User-Agent": (f"BloodNet-Academic/1.0 ({settings.GEOCODING_CONTACT_EMAIL})"),
                "Accept": "application/json",
            },
        )

        with urlopen(api_request, timeout=10) as response:
            data = json.loads(response.read().decode("utf-8"))

        if data.get("error"):
            return JsonResponse({"success": False, "message": "Address not found."}, status=404)

        address = data.get("address", {})

        city = (
            address.get("city")
            or address.get("town")
            or address.get("village")
            or address.get("municipality")
            or address.get("county")
            or address.get("state_district")
            or ""
        )

        result = {
            "success": True,
            "address": data.get("display_name", ""),
            "city": city,
            "state": address.get("state", ""),
            "pincode": address.get("postcode", ""),
            "district": address.get("state_district", ""),
            "country": address.get("country", ""),
            "latitude": latitude,
            "longitude": longitude,
        }

        cache.set(cache_key, result, timeout=86400)

        return JsonResponse(result)

    except Exception:
        return JsonResponse(
            {
                "success": False,
                "message": ("Unable to fetch address. Please enter your address manually."),
            },
            status=503,
        )


@login_required
def notifications(request):

    user = request.user

    current_filter = request.GET.get("filter", "all")

    if current_filter not in ["all", "unread"]:
        current_filter = "all"

    queryset = Notification.objects.filter(user=user).order_by("-created_date", "-pk")

    total_count = queryset.count()

    unread_count = queryset.filter(is_read=False).count()

    if current_filter == "unread":
        queryset = queryset.filter(is_read=False)

    paginator = Paginator(queryset, 10)

    page_number = request.GET.get("page")

    page_obj = paginator.get_page(page_number)

    return render(
        request,
        "core/notifications.html",
        dict(
            context(user),
            title="Notifications",
            page_obj=page_obj,
            total_count=total_count,
            unread_count=unread_count,
            current_filter=current_filter,
        ),
    )


@login_required
@require_POST
def mark_notification_read(request, pk):

    notification = get_object_or_404(Notification, pk=pk, user=request.user)

    if not notification.is_read:
        notification.is_read = True

        notification.save(update_fields=["is_read"])

    current_filter = request.POST.get("filter", "all")

    if current_filter == "unread":
        return redirect("/notifications/?filter=unread")

    return redirect("notifications")


@login_required
@require_POST
def mark_all_notifications_read(request):

    updated_count = Notification.objects.filter(user=request.user, is_read=False).update(
        is_read=True
    )

    if updated_count:
        messages.success(request, f"{updated_count} notifications marked as read.")

    else:
        messages.info(request, "You have no unread notifications.")

    return redirect("notifications")


def format_detail_value(obj, field):

    value = getattr(obj, field, None)

    if value is None or value == "":
        return "Not available"

    # Display readable model choice labels

    display_method = getattr(obj, f"get_{field}_display", None)

    if callable(display_method):
        return display_method()

    # Boolean fields

    if isinstance(value, bool):
        return "Yes" if value else "No"

    # DateTime fields

    if isinstance(value, datetime):
        if timezone.is_aware(value):
            value = timezone.localtime(value)

        return value.strftime("%d %b %Y, %I:%M %p")

    # Date fields

    if isinstance(value, date):
        return value.strftime("%d %b %Y")

    # Time fields

    if isinstance(value, time):
        return value.strftime("%I:%M %p")

    # User information

    if isinstance(value, User):
        return value.get_full_name() or value.email

    # Blood stock reference

    if isinstance(value, BloodStock):
        return f"{value.blood_group} - {value.get_blood_component_display()}"

    # Savings account reference

    if isinstance(value, BloodSavingsAccount):
        return value.account_number

    # Donation reference

    if isinstance(value, Donation):
        return f"Donation #{value.pk}"

    # Redemption reference

    if isinstance(value, BloodRedemption):
        return f"Redemption #{value.pk}"

    # Volunteer reference

    if isinstance(value, Volunteer):
        return value.user.get_full_name() or value.user.email

    return str(value)


@login_required
@require_http_methods(["GET", "POST"])
def process_donation_stock_view(request, pk):

    u = request.user

    # 1. Validate role

    if role(u) != "Blood_Bank":
        raise PermissionDenied("Only blood banks can process donation stock.")

    # 2. Get approved Blood Bank

    current_bank = bank(u)

    # 3. Fetch authorized donation

    donation = get_object_or_404(
        Donation.objects.select_related("donor", "donor__user", "blood_bank"),
        pk=pk,
        blood_bank=current_bank,
    )

    # 4. Validate donation status

    if donation.verification_status != "Verified":
        messages.error(request, "Only verified donations can be processed.")

        return redirect("detail", k="donations", pk=donation.pk)

    # 5. Prevent duplicate processing

    if donation.stock_processed:
        messages.warning(request, "Stock has already been processed for this donation.")

        return redirect("detail", k="donations", pk=donation.pk)

    # 6. Initialize form

    form = DonationStockProcessForm(
        request.POST if request.method == "POST" else None, donation=donation
    )

    # 7. Handle form submission

    if request.method == "POST" and form.is_valid():
        try:
            s.process_donation_stock(
                donation_id=donation.pk,
                actor=u,
                components=form.cleaned_data["components"],
                medical_clearance=(form.cleaned_data["medical_clearance"]),
                remarks=form.cleaned_data["remarks"],
            )

            messages.success(request, "Donation stock processed successfully.")

            return redirect("detail", k="donations", pk=donation.pk)

        except ValidationError as e:
            form.add_error(None, e)

        except IntegrityError:
            form.add_error(None, "Unable to process stock due to a conflicting database record.")

    # 8. Prepare template context

    c = context(u)

    c.update(title="Process Donation Stock", form=form, donation=donation)

    return render(request, "core/process_donation_stock.html", c)


@login_required
def detail(request, k, pk):

    u = request.user

    r = role(u)

    # 1. Validate module

    if k not in DETAIL_CONFIG:
        raise Http404("Record type not found.")

    # 2. Role-based authorized queryset

    queryset = scoped(u, k)

    # 3. Fetch individual record

    obj = get_object_or_404(queryset, pk=pk)

    # 4. Get allowed fields

    fields = DETAIL_CONFIG[k].copy()

    private_fields = DETAIL_PRIVATE_FIELDS.get(r, {}).get(k, [])

    fields.extend(private_fields)

    if k == "donations":
        fields.extend(["donation_reference", "rejection_reason"])

        if r in ["Admin", "Blood_Bank"]:
            fields.extend(
                [
                    "stock_processed",
                    "stock_processed_date",
                    "stock_processed_by",
                    "processing_remarks",
                ]
            )

        fields = list(dict.fromkeys(fields))

    # Redemption authorization information

    redemption_authorization = None

    if k == "redemptions":
        redemption_authorization = {
            "reference": obj.authorization_reference,
            "recipient_name": obj.recipient_name,
            "hospital_name": obj.hospital_name,
            "blood_bank": obj.blood_bank.bank_name,
            "blood_group": obj.blood_group,
            "blood_component": (obj.get_blood_component_display()),
            "required_units": obj.required_units,
            "credits_used": obj.credits_used,
            "request_date": obj.request_date,
            "status": obj.status,
            "physical_issuance_confirmed": (obj.physical_issuance_confirmed),
            "issued_date": obj.issued_date,
            "issued_by": (obj.issued_by.get_full_name() or obj.blood_bank.bank_name)
            if obj.issued_by
            else None,
            "processed_by": (
                obj.processed_by.get_full_name() or obj.processed_by.get_role_display()
            )
            if obj.processed_by
            else None,
            "processed_date": obj.processed_date,
            "rejection_reason": obj.rejection_reason,
        }

        if "medical_checks" in fields:
            redemption_authorization["medical_checks"] = obj.medical_checks

    # 5. Emergency patient privacy

    if k == "emergencies" and r == "Blood_Bank":
        current_bank = bank(u)

        if obj.assigned_blood_bank_id == current_bank.pk:
            fields.extend(
                [
                    "patient_name",
                    "location",
                    "accepted_by",
                    "fulfilled_by",
                    "fulfilment_remarks",
                    "rejection_reason",
                    "processed_by",
                ]
            )

    # 6. Prepare detail information

    detail_fields = []

    for field in fields:
        try:
            model_field = obj._meta.get_field(field)

            label = str(model_field.verbose_name).title()

        except FieldDoesNotExist:
            label = field.replace("_", " ").title()

        detail_fields.append(
            {"name": field, "label": label, "value": format_detail_value(obj, field)}
        )

    if (
        k == "emergencies"
        and obj.callback_number
        and (
            r == "Donor"
            or (
                r == "Blood_Bank"
                and obj.assigned_blood_bank_id == current_bank.pk
                and obj.status == "Accepted"
            )
        )
    ):
        detail_fields.append(
            dict(name="callback_number", label="Contact phone", value=obj.callback_number)
        )
    contact = None
    if k == "banks":
        contact = obj
    elif k == "emergencies" and r == "Donor":
        contact = obj.assigned_blood_bank
    if contact:
        for label, value in [
            ("Bank address", f"{contact.address}, {contact.city}"),
            ("Bank phone", contact.user.mobile),
            ("Bank email", contact.user.email),
        ]:
            if value:
                detail_fields.append(dict(name="contact", label=label, value=value))

    # 7. Determine record status

    record_status = getattr(obj, "status", None)

    if record_status is None:
        record_status = getattr(obj, "verification_status", None)

    if record_status is None:
        record_status = getattr(obj, "availability_status", None)

    # 8. Status badge class

    success_statuses = [
        "Approved",
        "Verified",
        "Completed",
        "Fulfilled",
        "Issued",
        "Participated",
        "Available",
    ]

    danger_statuses = ["Rejected", "Cancelled", "Expired", "Unavailable"]

    if record_status in success_statuses:
        status_class = "status-success"

    elif record_status in danger_statuses:
        status_class = "status-danger"

    else:
        status_class = "status-pending"

    # 9. Template context

    c = context(u)

    c.update(
        k=k,
        title=k.replace("-", " ").title(),
        record_id=obj.pk,
        detail_fields=detail_fields,
        record_status=(record_status.replace("_", " ") if record_status else ""),
        status_class=status_class,
        record_actions=actions(u, k, obj),
        has_receipt=(k == "donations" and bool(obj.receipt_file)),
        can_edit_camp=(k == "camps" and r == "Admin" and obj.status == "Upcoming"),
    )

    if k == "donations":
        c["can_process_stock"] = (
            r == "Blood_Bank"
            and obj.blood_bank.user_id == u.pk
            and obj.verification_status == "Verified"
            and not obj.stock_processed
        )

        c["stock_processed"] = obj.stock_processed

        c["show_stock_processing"] = r in ["Admin", "Blood_Bank"]

        if r in ["Admin", "Blood_Bank"]:
            c["processed_stock_transactions"] = (
                BloodStockTransaction.objects.filter(
                    blood_bank=obj.blood_bank, transaction_type="Donation", reference_id=obj.pk
                )
                .select_related("blood_stock")
                .order_by("transaction_date", "pk")
            )

    c["redemption_authorization"] = redemption_authorization

    return render(request, "core/detail.html", c)


@login_required
@require_http_methods(["GET", "POST"])
def edit_camp(request, pk):

    u = request.user

    # 1. Only Admin can edit camps

    if role(u) != "Admin":
        raise PermissionDenied("Only Admin can edit donation camps.")

    # 2. Prepare camp form

    CampForm = form_for(DonationCamp, FIELDS["camps"])

    # 3. Handle POST request

    if request.method == "POST":
        try:
            with transaction.atomic():
                camp = get_object_or_404(DonationCamp.objects.select_for_update(), pk=pk)

                if not s.camp_registration_open(camp):
                    messages.error(
                        request, "Only upcoming camps that have not started can be edited."
                    )

                    return redirect("detail", k="camps", pk=pk)

                form = CampForm(request.POST, instance=camp)

                if form.is_valid():
                    camp_date = form.cleaned_data["camp_date"]

                    start_time = form.cleaned_data["start_time"]

                    end_time = form.cleaned_data["end_time"]

                    # 4. Validate camp date

                    if camp_date < timezone.localdate():
                        form.add_error("camp_date", "Camp date cannot be in the past.")

                    # 5. Validate camp timing

                    if end_time <= start_time:
                        form.add_error("end_time", "End time must be after start time.")

                    # Validate updated start datetime

                    if not form.errors:
                        updated_start, updated_end = s.camp_schedule(form.instance)

                        if updated_start <= timezone.now():
                            form.add_error("start_time", "Camp start time must be in the future.")

                    if not form.errors:
                        changed_fields = form.changed_data

                        # 6. Avoid unnecessary updates

                        if not changed_fields:
                            messages.info(request, "No changes were made.")

                            return redirect("detail", k="camps", pk=pk)

                        # 7. Save updated camp

                        camp = form.save()

                        # 8. Important notification fields

                        important_fields = {
                            "camp_name",
                            "camp_date",
                            "start_time",
                            "end_time",
                            "address",
                            "city",
                            "state",
                            "pincode",
                            "latitude",
                            "longitude",
                            "collaboration_enabled",
                        }

                        # 9. Notify approved participants

                        if important_fields.intersection(changed_fields):
                            message = (
                                f'Donation camp "{camp.camp_name}" '
                                f"has been updated.\n\n"
                                f"Date: {camp.camp_date}\n"
                                f"Start time: {camp.start_time}\n"
                                f"End time: {camp.end_time}\n"
                                f"Address: {camp.address}\n"
                                f"City: {camp.city}\n"
                                f"State: {camp.state}\n"
                                f"Pincode: {camp.pincode}\n\n"
                                "Please sign in to BloodNet "
                                "to review the updated details."
                            )

                            s.notify_camp_members(
                                camp,
                                "Donation Camp Updated",
                                message,
                                statuses=("Pending", "Approved"),
                            )

                        messages.success(request, "Donation camp updated successfully.")

                        return redirect("detail", k="camps", pk=camp.pk)

        except (ValidationError, IntegrityError) as e:
            form.add_error(None, str(e))

    # 10. Handle GET request

    else:
        camp = get_object_or_404(DonationCamp, pk=pk)

        if camp.status != "Upcoming":
            messages.error(request, "Only upcoming camps can be edited.")

            return redirect("detail", k="camps", pk=pk)

        form = CampForm(instance=camp)

    # 11. Render edit form

    return render(
        request, "core/form.html", dict(context(u), form=form, title="Edit Donation Camp")
    )


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def nearby_blood_banks(request):

    u = request.user

    r = role(u)

    if r not in ["Admin", "Blood_Bank", "Donor"]:
        raise PermissionDenied

    if r == "Blood_Bank":
        bank(u)

    params = request.POST if request.method == "POST" else request.GET
    form = NearbyBloodBankForm(params or None)

    results = []

    searched = False

    location_used = False

    if form.is_bound and form.is_valid():
        data = form.cleaned_data

        latitude = data.get("latitude")

        longitude = data.get("longitude")

        location_used = latitude is not None and longitude is not None

        results = s.find_nearby_blood_banks(
            blood_group=data["blood_group"],
            blood_component=data["blood_component"],
            required_units=data["required_units"],
            city=data.get("city", ""),
            bank_name=data.get("bank_name", ""),
            radius=data.get("radius"),
            latitude=latitude,
            longitude=longitude,
        )

        searched = True

    paginator = Paginator(results, 10)

    page_obj = paginator.get_page(params.get("page"))

    query_params = request.GET.copy()
    query_params.pop("page", None)

    c = context(u)

    c.update(
        form=form,
        page_obj=page_obj,
        searched=searched,
        location_used=location_used,
        total_records=paginator.count,
        radius=form.cleaned_data.get("radius") if searched else None,
        pagination_query=query_params.urlencode(),
    )

    response = render(request, "core/nearby_banks.html", c)
    response["Cache-Control"] = "private, no-store"

    response["Referrer-Policy"] = "same-origin"

    return response


@require_POST
@never_cache
def address_search(request):
    """Resolve an explicit address search, never a stream of keystrokes."""
    from hashlib import sha256

    from .utils import valid_coordinates

    query = " ".join(request.POST.get("address", "").split())
    if not 3 <= len(query) <= 350:
        return JsonResponse({"message": "Enter a city, address or PIN (3–350 characters)."}, status=400)

    key = "address:" + sha256(query.casefold().encode()).hexdigest()
    cached = cache.get(key)
    if cached is not None:
        return JsonResponse(cached)
    if not cache.add("nominatim_request_lock", True, timeout=2):
        return JsonResponse({"message": "Please wait two seconds and try again."}, status=429)

    params = urlencode({
        "q": query, "format": "jsonv2", "addressdetails": 1, "limit": 5,
        "countrycodes": "in", "accept-language": "en",
    })
    lookup = Request(
        f"{settings.GEOCODING_URL}/search?{params}",
        headers={"User-Agent": f"BloodNet-Academic/1.0 ({settings.GEOCODING_CONTACT_EMAIL})"},
    )
    try:
        with urlopen(lookup, timeout=8) as response:
            rows = json.load(response)
        if not isinstance(rows, list):
            raise ValueError
        matches = []
        for row in rows[:5]:
            if not isinstance(row, dict) or not valid_coordinates(row.get("lat"), row.get("lon")):
                continue
            address = row.get("address") or {}
            matches.append({
                "label": row.get("display_name", query),
                "latitude": float(row["lat"]),
                "longitude": float(row["lon"]),
                "city": address.get("city") or address.get("town") or address.get("village"),
                "state": address.get("state"),
                "pincode": address.get("postcode"),
            })
    except (OSError, ValueError, TypeError, AttributeError):
        return JsonResponse({"message": "Map search unavailable. Enter coordinates manually or use GPS."}, status=503)

    result = {"matches": matches}
    cache.set(key, result, timeout=86400 if matches else 300)
    return JsonResponse(result)
