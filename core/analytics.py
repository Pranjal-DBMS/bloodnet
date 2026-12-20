from datetime import date, datetime, time

from django.core.exceptions import PermissionDenied
from django.db.models import Count, DateTimeField, Q, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone

from .models import (
    BloodBank,
    BloodExchangeRequest,
    BloodRedemption,
    BloodSavingsAccount,
    BloodStock,
    CampCollaboration,
    Donation,
    DonationCamp,
    Donor,
    EmergencyBloodRequest,
    User,
    Volunteer,
    VolunteerParticipation,
)

BLOOD_GROUPS = ["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"]


BLOOD_COMPONENTS = ["Whole_Blood", "RBC", "Plasma", "Platelets"]


# 1. Status-wise record aggregation


def status_counts(queryset, field, statuses):

    rows = queryset.order_by().values(field).annotate(total=Count("pk"))

    counts = {row[field]: row["total"] for row in rows}

    return {status: counts.get(status, 0) for status in statuses}


# 2. Generate recent calendar months


def recent_months(number=6):

    today = timezone.localdate()

    current_month = today.year * 12 + today.month - 1

    months = []

    for offset in range(number - 1, -1, -1):
        month_index = current_month - offset

        year, month = divmod(month_index, 12)

        months.append(date(year, month + 1, 1))

    return months


# 3. Monthly record aggregation


def monthly_counts(queryset, field, months):

    model_field = queryset.model._meta.get_field(field)

    start_date = months[0]

    last_month = months[-1]

    if last_month.month == 12:
        end_date = date(last_month.year + 1, 1, 1)

    else:
        end_date = date(last_month.year, last_month.month + 1, 1)

    # Convert dates to timezone-aware datetime
    # only for DateTimeField

    if isinstance(model_field, DateTimeField):
        current_timezone = timezone.get_current_timezone()

        start_date = timezone.make_aware(datetime.combine(start_date, time.min), current_timezone)

        end_date = timezone.make_aware(datetime.combine(end_date, time.min), current_timezone)

    rows = (
        queryset.filter(**{f"{field}__gte": start_date, f"{field}__lt": end_date})
        .order_by()
        .annotate(month=TruncMonth(field))
        .values("month")
        .annotate(total=Count("pk"))
        .order_by("month")
    )

    counts = {row["month"].strftime("%Y-%m"): row["total"] for row in rows}

    return [counts.get(month.strftime("%Y-%m"), 0) for month in months]


# 4. Admin dashboard analytics


def get_admin_analytics(actor):

    # Admin-only authorization

    if not (
        actor.is_authenticated and actor.is_active and (actor.is_superuser or actor.role == "Admin")
    ):
        raise PermissionDenied("Only Admin can access system analytics.")

    # 5. User statistics

    user_summary = User.objects.aggregate(
        total_users=Count("pk"),
        active_users=Count("pk", filter=Q(is_active=True)),
        inactive_users=Count("pk", filter=Q(is_active=False)),
    )

    donor_summary = Donor.objects.aggregate(
        total=Count("pk"), active=Count("pk", filter=Q(user__is_active=True))
    )

    volunteer_summary = Volunteer.objects.aggregate(
        total=Count("pk"), active=Count("pk", filter=Q(user__is_active=True))
    )

    # 6. Blood bank statistics

    bank_status = status_counts(
        BloodBank.objects.all(), "verification_status", ["Pending", "Approved", "Rejected"]
    )

    active_approved_banks = BloodBank.objects.filter(
        verification_status="Approved", user__is_active=True
    ).count()

    # 7. Blood inventory
    # Include only active and approved banks

    stock_queryset = BloodStock.objects.filter(
        blood_bank__verification_status="Approved", blood_bank__user__is_active=True
    )

    inventory_rows = (
        stock_queryset.order_by()
        .values("blood_group", "blood_component")
        .annotate(total=Sum("available_units", default=0))
    )

    inventory_matrix = {
        group: {component: 0 for component in BLOOD_COMPONENTS} for group in BLOOD_GROUPS
    }

    for row in inventory_rows:
        group = row["blood_group"]

        component = row["blood_component"]

        if group in inventory_matrix and component in BLOOD_COMPONENTS:
            inventory_matrix[group][component] = row["total"]

    inventory_table = []

    for group in BLOOD_GROUPS:
        components = inventory_matrix[group]

        inventory_table.append(
            {
                "blood_group": group,
                "whole_blood": components["Whole_Blood"],
                "rbc": components["RBC"],
                "plasma": components["Plasma"],
                "platelets": components["Platelets"],
                "total": sum(components.values()),
            }
        )

    total_stock_units = sum(row["total"] for row in inventory_table)

    # 8. Donation statistics

    donation_status = status_counts(
        Donation.objects.all(), "verification_status", ["Pending", "Verified", "Rejected"]
    )

    verified_donations = Donation.objects.filter(verification_status="Verified")

    donation_summary = verified_donations.aggregate(
        total_donated_units=Sum("donated_units", default=0),
        processed_count=Count("pk", filter=Q(stock_processed=True)),
        awaiting_processing_count=Count("pk", filter=Q(stock_processed=False)),
    )

    # 9. Blood savings statistics

    savings = BloodSavingsAccount.objects.aggregate(
        total_accounts=Count("pk"),
        total_credits=Sum("total_credits", default=0),
        reserved_credits=Sum("reserved_credits", default=0),
        redeemed_credits=Sum("redeemed_credits", default=0),
    )

    savings["available_credits"] = (
        savings["total_credits"] - savings["reserved_credits"] - savings["redeemed_credits"]
    )

    # 10. Redemption statistics

    redemption_status = status_counts(
        BloodRedemption.objects.all(),
        "status",
        ["Pending_Issuance", "Issued", "Rejected", "Cancelled"],
    )

    # 11. Emergency statistics

    emergency_status = status_counts(
        EmergencyBloodRequest.objects.all(),
        "status",
        ["Pending", "Accepted", "Fulfilled", "Rejected", "Cancelled", "Expired"],
    )

    open_emergencies = emergency_status["Pending"] + emergency_status["Accepted"]

    critical_emergencies = EmergencyBloodRequest.objects.filter(
        status__in=["Pending", "Accepted"],
        urgency_level="Critical",
        required_datetime__gt=timezone.now(),
    ).count()

    # 12. Exchange statistics

    exchange_status = status_counts(
        BloodExchangeRequest.objects.all(),
        "status",
        ["Pending", "Approved", "In_Transit", "Completed", "Rejected", "Cancelled"],
    )

    # 13. Camp statistics

    camp_status = status_counts(
        DonationCamp.objects.all(), "status", ["Upcoming", "Completed", "Cancelled"]
    )

    participation_statuses = ["Pending", "Approved", "Rejected", "Participated", "Cancelled"]

    collaboration_status = status_counts(
        CampCollaboration.objects.all(), "status", participation_statuses
    )

    volunteer_status = status_counts(
        VolunteerParticipation.objects.all(), "status", participation_statuses
    )

    # 14. Monthly trends

    months = recent_months(6)

    monthly_donations = monthly_counts(verified_donations, "donation_date", months)

    monthly_emergencies = monthly_counts(
        EmergencyBloodRequest.objects.all(), "request_date", months
    )

    # 15. Chart datasets

    charts = {
        "inventory": {
            "labels": BLOOD_GROUPS,
            "datasets": [
                {
                    "label": component.replace("_", " "),
                    "data": [inventory_matrix[group][component] for group in BLOOD_GROUPS],
                }
                for component in BLOOD_COMPONENTS
            ],
        },
        "donations": {
            "labels": list(donation_status.keys()),
            "data": list(donation_status.values()),
        },
        "emergencies": {
            "labels": list(emergency_status.keys()),
            "data": list(emergency_status.values()),
        },
        "redemptions": {
            "labels": [label.replace("_", " ") for label in redemption_status.keys()],
            "data": list(redemption_status.values()),
        },
        "exchanges": {
            "labels": [label.replace("_", " ") for label in exchange_status.keys()],
            "data": list(exchange_status.values()),
        },
        "savings": {
            "labels": ["Available", "Reserved", "Redeemed"],
            "data": [
                savings["available_credits"],
                savings["reserved_credits"],
                savings["redeemed_credits"],
            ],
        },
        "monthly": {
            "labels": [month.strftime("%b %Y") for month in months],
            "donations": monthly_donations,
            "emergencies": monthly_emergencies,
        },
    }

    # 16. Dashboard KPI cards

    kpis = [
        {"label": "Registered Donors", "value": donor_summary["total"], "module": "donors"},
        {"label": "Active Approved Blood Banks", "value": active_approved_banks, "module": "banks"},
        {"label": "Available Stock Units", "value": total_stock_units, "module": "stock"},
        {"label": "Open Emergencies", "value": open_emergencies, "module": "emergencies"},
        {"label": "Critical Emergencies", "value": critical_emergencies, "module": "emergencies"},
        {
            "label": "Verified Donations",
            "value": donation_status["Verified"],
            "module": "donations",
        },
        {
            "label": "Available Blood Credits",
            "value": savings["available_credits"],
            "module": "accounts",
        },
        {
            "label": "Registered Volunteers",
            "value": volunteer_summary["total"],
            "module": "volunteers",
        },
    ]

    # 17. Return complete analytics data

    return {
        "kpis": kpis,
        "users": user_summary,
        "donors": donor_summary,
        "volunteers": volunteer_summary,
        "banks": bank_status,
        "active_approved_banks": active_approved_banks,
        "inventory_table": inventory_table,
        "total_stock_units": total_stock_units,
        "donations": donation_status,
        "donation_summary": donation_summary,
        "savings": savings,
        "redemptions": redemption_status,
        "emergencies": emergency_status,
        "open_emergencies": open_emergencies,
        "critical_emergencies": critical_emergencies,
        "exchanges": exchange_status,
        "camps": camp_status,
        "collaborations": collaboration_status,
        "participations": volunteer_status,
        "charts": charts,
    }
