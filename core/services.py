import logging
from datetime import datetime

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import models, transaction
from django.utils import timezone

from .models import (
    COMPONENT,
    GROUP,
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
from .utils import calculate_distance


def require(condition, message):
    if not condition:
        raise ValidationError(message)


def notify(user, title, message):
    Notification.objects.create(user=user, title=title, message=message)

    def email():
        if settings.EMAIL_BACKEND.endswith("smtp.EmailBackend") and user.email.lower().endswith(".invalid"):
            return
        try:
            send_mail(title, message, settings.DEFAULT_FROM_EMAIL, [user.email])
        except Exception:
            logging.exception("Notification delivery failed")

    transaction.on_commit(email)


def stock(bank, g, c):

    stock_record, created = BloodStock.objects.select_for_update().get_or_create(
        blood_bank=bank, blood_group=g, blood_component=c
    )

    return stock_record


def check_stock_alert(stock_record):

    current_state = stock_record.stock_status

    previous_state = stock_record.alert_state

    # Prevent duplicate alerts

    if current_state == previous_state:
        return

    # Update stored alert state

    stock_record.alert_state = current_state

    stock_record.save(update_fields=["alert_state"])

    # Stock has recovered

    if current_state == "Sufficient":
        return

    # Determine notification title

    if current_state == "Out_of_Stock":
        title = "Critical Alert: Blood Out of Stock"

    else:
        title = "Low Blood Stock Alert"

    threshold = settings.BLOOD_LOW_STOCK_THRESHOLD

    message = (
        f"Blood Bank: "
        f"{stock_record.blood_bank.bank_name}\n\n"
        f"Blood Group: "
        f"{stock_record.blood_group}\n"
        f"Blood Component: "
        f"{stock_record.get_blood_component_display()}\n"
        f"Available Units: "
        f"{stock_record.available_units}\n"
        f"Low Stock Threshold: "
        f"{threshold}\n"
        f"Stock Status: "
        f"{stock_record.stock_status_label}\n\n"
        "Please review your blood inventory "
        "and arrange replenishment if required."
    )

    notify(stock_record.blood_bank.user, title, message)


def normalize_donation_reference(reference):

    reference = (reference or "").strip().upper()

    require(bool(reference), "Donation reference number is required.")

    require(len(reference) <= 100, "Donation reference cannot exceed 100 characters.")

    return reference


@transaction.atomic
def create_donation(donation, actor):

    require(actor.is_active, "Inactive users cannot submit donations.")

    # 1. Normalize donation reference

    donation.donation_reference = normalize_donation_reference(donation.donation_reference)

    # 2. Validate Blood Bank

    require(
        donation.blood_bank.verification_status == "Approved"
        and donation.blood_bank.user.is_active,
        "Selected blood bank is not approved or active.",
    )

    # 3. Validate actor permissions

    if actor.role == "Donor":
        require(donation.donor.user_id == actor.pk, "You cannot submit another donor’s donation.")

        require(bool(donation.receipt_file), "Donation receipt is required.")

        require(donation.receipt_file.size <= 5 * 1024 * 1024, "Receipt file cannot exceed 5 MB.")

        require(
            donation.receipt_file.name.lower().endswith((".pdf", ".jpg", ".jpeg", ".png")),
            "Only PDF, JPG, JPEG and PNG files are allowed.",
        )

        require(donation.camp_id is None, "Only blood banks can record camp donations.")

    elif actor.role == "Blood_Bank":
        require(
            donation.blood_bank.user_id == actor.pk,
            "You cannot record donations for another blood bank.",
        )

    else:
        raise ValidationError("You are not authorized to submit donations.")

    # 4. Validate donor

    require(donation.donor.user.is_active, "Selected donor is inactive.")

    require(
        donation.blood_group == donation.donor.blood_group,
        "Blood group does not match donor profile.",
    )

    # 5. Validate donation details

    require(
        donation.donation_date <= timezone.localdate(), "Donation date cannot be in the future."
    )

    require(donation.donated_units > 0, "Donated units must be greater than zero.")

    # 6. Validate camp donation

    if donation.camp_id:
        camp = DonationCamp.objects.select_for_update().get(pk=donation.camp_id)

        require(
            camp.status in ["Upcoming", "Completed"],
            "Donation cannot be recorded for a cancelled camp.",
        )

        require(donation.donation_date == camp.camp_date, "Donation date must match the camp date.")

        start, end = camp_schedule(camp)

        require(timezone.now() >= start, "Donation cannot be recorded before the camp starts.")

        collaboration = (
            CampCollaboration.objects.select_for_update()
            .filter(
                camp=camp, blood_bank=donation.blood_bank, status__in=["Approved", "Participated"]
            )
            .first()
        )

        require(collaboration is not None, "Blood bank is not approved for this camp.")

        donation.camp = camp

    # 7. Prevent duplicate donation references

    require(
        not Donation.objects.filter(
            blood_bank=donation.blood_bank, donation_reference__iexact=(donation.donation_reference)
        ).exists(),
        "A donation with this reference already exists.",
    )

    # 8. Save donation

    donation.verification_status = "Pending"

    donation.verified_by = None

    donation.verified_date = None

    donation.rejection_reason = ""

    donation.save()

    # 9. Notify concerned user

    if actor.role == "Donor":
        notify(
            donation.blood_bank.user,
            "New Donation Verification Request",
            (f"Donation {donation.donation_reference} has been submitted for verification."),
        )

    else:
        notify(
            donation.donor.user,
            "Donation Recorded",
            (
                f"Your donation {donation.donation_reference} "
                "has been recorded and is awaiting verification."
            ),
        )

    return donation


@transaction.atomic
def verify(d, actor, approve, rejection_reason=""):

    # 1. Fetch and lock donation

    d = Donation.objects.select_for_update().get(pk=d.pk)

    # 2. Verify authorization

    require(
        actor.is_active and actor.role == "Blood_Bank" and not actor.is_superuser,
        "Only authorized blood banks can verify donations.",
    )

    require(d.blood_bank.user_id == actor.pk, "You cannot verify another blood bank’s donation.")

    require(d.blood_bank.verification_status == "Approved", "Blood bank is not approved.")

    # 3. Prevent repeated verification

    require(d.verification_status == "Pending", "Donation has already been processed.")

    # 4. Handle rejection

    if not approve:
        rejection_reason = (rejection_reason or "").strip()

        require(len(rejection_reason) >= 5, "Please provide a valid rejection reason.")

        require(len(rejection_reason) <= 1000, "Rejection reason cannot exceed 1000 characters.")

        d.verification_status = "Rejected"

        d.rejection_reason = rejection_reason

        d.verified_by = actor

        d.verified_date = timezone.now()

        d.save(
            update_fields=[
                "verification_status",
                "rejection_reason",
                "verified_by",
                "verified_date",
            ]
        )

        notify(
            d.donor.user,
            "Donation Rejected",
            (f"Donation #{d.pk} was rejected. Reason: {rejection_reason}"),
        )

        return d

    # 5. Validate donation before approval

    require(bool(d.donation_reference), "Donation reference is missing.")

    require(d.donor.user.is_active, "Donor account is inactive.")

    require(d.donation_date <= timezone.localdate(), "Invalid donation date.")

    require(d.blood_group == d.donor.blood_group, "Donor blood group does not match.")

    require(d.donated_units > 0, "Invalid donated units.")

    # 6. Prevent duplicate credit allocation

    require(
        not BloodCreditTransaction.objects.filter(donation=d).exists(),
        "Credits have already been allocated.",
    )

    # 7. Fetch and lock savings account

    account = BloodSavingsAccount.objects.select_for_update().get(donor=d.donor)

    # 8. Read configured credit value

    credits = settings.BLOOD_CREDITS_PER_DONATION

    require(credits > 0, "Invalid blood credit configuration.")

    # 9. Mark donation as verified

    d.verification_status = "Verified"

    d.verified_by = actor

    d.verified_date = timezone.now()

    d.rejection_reason = ""

    d.save(
        update_fields=["verification_status", "verified_by", "verified_date", "rejection_reason"]
    )

    # 10. Allocate credits

    account.total_credits += credits

    account.save(update_fields=["total_credits"])

    # 11. Create credit transaction history

    BloodCreditTransaction.objects.create(
        account=account,
        donation=d,
        transaction_type="Credit",
        credits=credits,
        remarks=(f"Credits allocated for verified donation {d.donation_reference}."),
    )

    # 12. Update last donation date safely

    Donor.objects.filter(pk=d.donor_id).filter(
        models.Q(last_donation_date__isnull=True) | models.Q(last_donation_date__lt=d.donation_date)
    ).update(last_donation_date=d.donation_date)

    # 13. Donation verification notification

    notify(
        d.donor.user,
        "Donation Verified",
        (f"Your donation {d.donation_reference} has been successfully verified."),
    )

    # 14. Credit allocation notification

    notify(
        d.donor.user,
        "Blood Credits Allocated",
        (
            f"{credits} blood credit(s) have been added "
            "to your Blood Savings Account. "
            f"Available credits: {account.available_credits}."
        ),
    )

    return d


@transaction.atomic
def change(bank, g, c, delta, kind, ref=None, *, check_alert=True, remarks=""):

    # 1. Validate stock adjustment

    require(
        isinstance(delta, int) and not isinstance(delta, bool) and delta != 0,
        "Stock adjustment must be a non-zero integer.",
    )

    # 2. Fetch and lock stock record

    stock_record = stock(bank, g, c)

    # 3. Calculate updated stock

    updated_units = stock_record.available_units + delta

    # 4. Prevent negative stock

    require(updated_units >= 0, "Insufficient stock")

    require(updated_units <= 2147483647, "Stock exceeds the supported unit limit.")

    # 5. Update available stock

    stock_record.available_units = updated_units

    stock_record.save(update_fields=["available_units", "updated_date"])

    # 6. Create stock transaction history

    BloodStockTransaction.objects.create(
        blood_bank=bank,
        blood_stock=stock_record,
        units=delta,
        transaction_type=kind,
        reference_id=ref,
        remarks=remarks,
    )

    # 7. Check low-stock condition

    if check_alert:
        check_stock_alert(stock_record)

    # 8. Return updated stock

    return stock_record


@transaction.atomic
def process_donation_stock(donation_id, actor, components, medical_clearance, remarks):

    # 1. Validate actor

    require(
        actor.is_active and actor.role == "Blood_Bank" and not actor.is_superuser,
        "Only authorized blood banks can process donations.",
    )

    # 2. Fetch and lock donation

    donation = Donation.objects.select_for_update().filter(pk=donation_id).first()

    require(donation is not None, "Donation record not found.")

    blood_bank = donation.blood_bank

    # 3. Validate blood bank ownership

    require(blood_bank.user_id == actor.pk, "You cannot process another blood bank’s donation.")

    require(
        blood_bank.verification_status == "Approved" and blood_bank.user.is_active,
        "Blood bank is not approved or active.",
    )

    # 4. Validate donation status

    require(donation.verification_status == "Verified", "Only verified donations can be processed.")

    # 5. Prevent duplicate stock processing

    require(not donation.stock_processed, "Stock has already been processed for this donation.")

    require(
        not BloodStockTransaction.objects.filter(
            blood_bank=blood_bank, transaction_type="Donation", reference_id=donation.pk
        ).exists(),
        "Stock transaction already exists for this donation.",
    )

    # 6. Validate medical clearance

    require(medical_clearance is True, "Medical screening and processing confirmation is required.")

    remarks = (remarks or "").strip()

    require(10 <= len(remarks) <= 2000, "Enter processing remarks between 10 and 2000 characters.")

    # 7. Validate components

    allowed_components = {"Whole_Blood", "RBC", "Plasma", "Platelets"}

    require(
        isinstance(components, dict) and bool(components), "Select at least one blood component."
    )

    require(donation.donated_units > 0, "Invalid original donation quantity.")

    for component_name, quantity in components.items():
        require(component_name in allowed_components, "Invalid blood component.")

        require(
            isinstance(quantity, int) and not isinstance(quantity, bool) and quantity > 0,
            "Component units must be positive integers.",
        )

        require(
            quantity <= donation.donated_units,
            (f"{component_name} units cannot exceed the original donated units."),
        )

    # 8. Prevent whole blood double counting

    require(
        not ("Whole_Blood" in components and len(components) > 1),
        "Whole blood and processed components cannot be recorded together for the same donation.",
    )

    # 9. Add eligible units to physical inventory

    for component_name in sorted(components):
        quantity = components[component_name]

        change(
            bank=blood_bank,
            g=donation.blood_group,
            c=component_name,
            delta=quantity,
            kind="Donation",
            ref=donation.pk,
        )

    # 10. Mark donation stock as processed

    donation.stock_processed = True

    donation.stock_processed_date = timezone.now()

    donation.stock_processed_by = actor

    donation.processing_remarks = remarks

    donation.save(
        update_fields=[
            "stock_processed",
            "stock_processed_date",
            "stock_processed_by",
            "processing_remarks",
        ]
    )

    # 11. Prepare stock summary

    component_summary = ", ".join(
        f"{name.replace('_', ' ')}: {quantity} unit(s)" for name, quantity in components.items()
    )

    # 12. Notify Blood Bank

    notify(
        blood_bank.user,
        "Donation Stock Processed",
        (f"Donation #{donation.pk} has been processed. Inventory updated: {component_summary}."),
    )

    return donation


@transaction.atomic
def reserve(r, actor):

    require(
        actor.is_active and not actor.is_superuser and actor.role == "Donor",
        "Only active donors can create redemption requests.",
    )

    # 1. Prevent reservation of an existing request

    require(r.pk is None, "Redemption request already exists.")

    # 2. Validate required units

    require(
        isinstance(r.required_units, int)
        and not isinstance(r.required_units, bool)
        and r.required_units > 0,
        "Required units must be a positive integer.",
    )

    # 3. Validate recipient and hospital details

    r.recipient_name = (r.recipient_name or "").strip()

    r.hospital_name = (r.hospital_name or "").strip()

    require(1 <= len(r.recipient_name) <= 150, "Enter a valid recipient name.")

    require(1 <= len(r.hospital_name) <= 150, "Enter a valid hospital name.")

    # 4. Validate blood group and component

    valid_groups = {value for value, label in GROUP}

    valid_components = {value for value, label in COMPONENT}

    require(r.blood_group in valid_groups, "Invalid blood group.")

    require(r.blood_component in valid_components, "Invalid blood component.")

    # 5. Fetch and lock savings account

    account = BloodSavingsAccount.objects.select_for_update().filter(pk=r.account_id).first()

    require(account is not None, "Blood savings account not found.")

    # 6. Validate donor account

    donor_user = account.donor.user

    require(donor_user.pk == actor.pk, "You cannot use another donor’s savings account.")

    require(
        donor_user.is_active and donor_user.role == "Donor", "Donor account is not active or valid."
    )

    # 7. Validate selected Blood Bank

    blood_bank = r.blood_bank

    require(
        blood_bank.verification_status == "Approved" and blood_bank.user.is_active,
        "Selected blood bank is not approved or active.",
    )

    # 8. Validate savings account balance

    require(
        account.redeemed_credits + account.reserved_credits <= account.total_credits,
        "Invalid savings account balance.",
    )

    require(
        account.available_credits >= r.required_units,
        (f"Insufficient blood credits. Available credits: {account.available_credits}."),
    )

    # 9. Check physical blood stock

    stock_record = (
        BloodStock.objects.select_for_update()
        .filter(blood_bank=blood_bank, blood_group=r.blood_group, blood_component=r.blood_component)
        .first()
    )

    require(
        stock_record is not None and stock_record.available_units >= r.required_units,
        "Selected blood bank has insufficient blood stock.",
    )

    # 10. Prepare redemption request

    r.account = account

    r.credits_used = r.required_units

    r.status = "Pending_Issuance"

    r.issued_date = None

    r.medical_checks = ""

    r.physical_issuance_confirmed = False

    r.issued_by = None

    r.rejection_reason = ""

    r.processed_by = None

    r.processed_date = None

    r.save()

    # 11. Reserve digital credits

    account.reserved_credits += r.credits_used

    account.save(update_fields=["reserved_credits"])

    # 12. Create credit transaction history

    BloodCreditTransaction.objects.create(
        account=account,
        redemption=r,
        transaction_type="Reserve",
        credits=r.credits_used,
        remarks=(f"Credits reserved for redemption #{r.pk}."),
    )

    # 13. Notify donor

    notify(
        donor_user,
        "Redemption Authorization Generated",
        (
            f"Your redemption request #{r.pk} "
            "has been submitted successfully. "
            f"Authorization reference: "
            f"{r.authorization_reference}. "
            f"{r.credits_used} credit(s) reserved. "
            f"Available credits: "
            f"{account.available_credits}. "
            "Physical issuance is subject to medical "
            "verification and stock availability."
        ),
    )

    # 14. Notify Blood Bank

    notify(
        blood_bank.user,
        "New Blood Redemption Request",
        (
            f"Authorization reference: "
            f"{r.authorization_reference}. "
            f"Request received for "
            f"{r.required_units} unit(s) of "
            f"{r.blood_group} "
            f"{r.get_blood_component_display()}. "
            "Medical verification and physical "
            "issuance are pending."
        ),
    )

    return r


@transaction.atomic
def redeem(r, actor, action, checks="", physical_issuance_confirmed=False, rejection_reason=""):

    # 1. Validate requested action

    require(action in ["Issued", "Rejected", "Cancelled"], "Invalid redemption action.")

    # 2. Validate logged-in user

    require(actor.is_active and not actor.is_superuser, "Unauthorized redemption action.")

    # 3. Fetch and lock redemption record

    r = BloodRedemption.objects.select_for_update().filter(pk=r.pk).first()

    require(r is not None, "Redemption request not found.")

    # 4. Prevent repeated processing

    require(r.status == "Pending_Issuance", "Redemption request has already been processed.")

    # 5. Fetch and lock savings account

    account = BloodSavingsAccount.objects.select_for_update().get(pk=r.account_id)

    donor_user = account.donor.user

    blood_bank = r.blood_bank

    # 6. Role-based authorization

    if action in ["Issued", "Rejected"]:
        require(
            actor.role == "Blood_Bank", "Only blood banks can issue or reject redemption requests."
        )

        require(
            blood_bank.user_id == actor.pk, "You cannot process another blood bank’s redemption."
        )

        require(
            blood_bank.verification_status == "Approved" and blood_bank.user.is_active,
            "Blood bank is not approved or active.",
        )

    elif action == "Cancelled":
        require(actor.role == "Donor", "Only the concerned donor can cancel this request.")

        require(donor_user.pk == actor.pk, "You cannot cancel another donor’s redemption.")

    # 7. Validate credit and quantity consistency

    require(
        r.required_units > 0 and r.credits_used > 0, "Invalid redemption quantity or credit amount."
    )

    require(
        r.credits_used == r.required_units,
        "Redemption credit amount does not match required units.",
    )

    require(
        account.redeemed_credits + account.reserved_credits <= account.total_credits,
        "Invalid savings account balance.",
    )

    require(account.reserved_credits >= r.credits_used, "Insufficient reserved credits.")

    # 8. Validate original reservation transaction

    reservation = BloodCreditTransaction.objects.filter(
        account=account, redemption=r, transaction_type="Reserve"
    )

    require(
        reservation.count() == 1 and reservation.filter(credits=r.credits_used).exists(),
        "Valid credit reservation transaction not found.",
    )

    # 9. Prevent duplicate credit settlement

    require(
        not BloodCreditTransaction.objects.filter(
            redemption=r, transaction_type__in=["Redeem", "Release"]
        ).exists(),
        "Redemption credits have already been settled.",
    )

    # 10. Normalize input values

    checks = (checks or "").strip()

    rejection_reason = (rejection_reason or "").strip()

    processed_time = timezone.now()

    # 11. Handle physical blood issuance

    if action == "Issued":
        require(donor_user.is_active, "Donor account is inactive.")

        require(10 <= len(checks) <= 2000, "Record medical checks between 10 and 2000 characters.")

        require(physical_issuance_confirmed is True, "You must confirm physical blood issuance.")

        # Deduct physical stock

        change(
            bank=blood_bank,
            g=r.blood_group,
            c=r.blood_component,
            delta=-r.required_units,
            kind="Issue",
            ref=r.pk,
        )

        # Convert reserved credits into redeemed credits

        account.reserved_credits -= r.credits_used

        account.redeemed_credits += r.credits_used

        # Record issuance details

        r.medical_checks = checks

        r.physical_issuance_confirmed = True

        r.issued_by = actor

        r.issued_date = processed_time

        r.rejection_reason = ""

        transaction_type = "Redeem"

        transaction_remarks = (
            f"Credits redeemed after physical blood issuance. "
            f"Authorization: {r.authorization_reference}."
        )

    # 12. Handle rejection

    elif action == "Rejected":
        require(
            5 <= len(rejection_reason) <= 1000,
            "Enter a rejection reason between 5 and 1000 characters.",
        )

        account.reserved_credits -= r.credits_used

        r.rejection_reason = rejection_reason

        r.medical_checks = ""

        r.physical_issuance_confirmed = False

        r.issued_by = None

        r.issued_date = None

        transaction_type = "Release"

        transaction_remarks = (
            f"Credits released after redemption rejection. "
            f"Authorization: {r.authorization_reference}."
        )

    # 13. Handle donor cancellation

    elif action == "Cancelled":
        account.reserved_credits -= r.credits_used

        r.rejection_reason = ""

        r.medical_checks = ""

        r.physical_issuance_confirmed = False

        r.issued_by = None

        r.issued_date = None

        transaction_type = "Release"

        transaction_remarks = (
            f"Credits released after donor cancellation. "
            f"Authorization: {r.authorization_reference}."
        )

    # 14. Record final action audit

    r.status = action

    r.processed_by = actor

    r.processed_date = processed_time

    # 15. Update savings account

    account.save(update_fields=["reserved_credits", "redeemed_credits"])

    # 16. Save redemption record

    r.save(
        update_fields=[
            "status",
            "medical_checks",
            "physical_issuance_confirmed",
            "issued_by",
            "issued_date",
            "rejection_reason",
            "processed_by",
            "processed_date",
        ]
    )

    # 17. Create credit transaction history

    BloodCreditTransaction.objects.create(
        account=account,
        redemption=r,
        transaction_type=transaction_type,
        credits=r.credits_used,
        remarks=transaction_remarks,
    )

    # 18. Prepare notification message

    if action == "Issued":
        notification_message = (
            f"Redemption {r.authorization_reference} "
            "has been issued successfully. "
            f"{r.required_units} unit(s) of "
            f"{r.blood_group} "
            f"{r.get_blood_component_display()} issued. "
            f"{r.credits_used} credit(s) redeemed."
        )

    elif action == "Rejected":
        notification_message = (
            f"Redemption {r.authorization_reference} "
            "has been rejected. "
            f"{r.credits_used} reserved credit(s) "
            "have been released. "
            "View your redemption details for the rejection reason."
        )

    else:
        notification_message = (
            f"Redemption {r.authorization_reference} "
            "has been cancelled by the donor. "
            f"{r.credits_used} reserved credit(s) "
            "have been released."
        )

    # 19. Notify donor

    notify(
        donor_user,
        f"Redemption {action}",
        (notification_message + f" Available credits: {account.available_credits}."),
    )

    # 20. Notify concerned Blood Bank

    notify(blood_bank.user, f"Redemption {action}", notification_message)

    return r


@transaction.atomic
def create_emergency_request(r, actor):

    require(
        actor.is_authenticated
        and actor.is_active
        and actor.role == "Donor"
        and not actor.is_superuser,
        "Only active donors can create emergency requests",
    )

    require(r.pk is None, "Emergency request already exists")

    require(Donor.objects.filter(user=actor).exists(), "Donor profile not found")

    require(r.required_units > 0, "Required units must be positive")

    require(r.required_datetime > timezone.now(), "Choose a future date and time")

    # Normalize input fields

    r.patient_name = r.patient_name.strip()
    r.hospital_name = r.hospital_name.strip()
    r.city = r.city.strip()
    r.location = r.location.strip()

    require(
        all([r.patient_name, r.hospital_name, r.city, r.location]),
        "All emergency details are required",
    )

    r.requester = actor

    r.status = "Pending"

    r.assigned_blood_bank = None

    r.full_clean()

    r.save()

    # Find relevant approved and active blood banks

    relevant_banks = BloodBank.objects.filter(
        verification_status="Approved", user__is_active=True, city__iexact=r.city
    ).select_related("user")

    # Notify requester

    notify(
        actor,
        "Emergency request submitted",
        (f"Your emergency request #{r.pk} has been submitted successfully."),
    )

    # Notify relevant blood banks

    for blood_bank in relevant_banks:
        notify(
            blood_bank.user,
            "New emergency blood request",
            (
                f"Emergency request #{r.pk}: "
                f"{r.required_units} unit(s) of "
                f"{r.blood_group} "
                f"{r.get_blood_component_display()} "
                f"required in {r.city}. "
                f"Urgency: {r.urgency_level}. "
                "Sign in to review the request."
            ),
        )

    return r


@transaction.atomic
def emergency(
    r,
    actor,
    action,
    physical_fulfilment_confirmed=False,
    fulfilment_remarks="",
    rejection_reason="",
):

    # 1. Validate requested action

    require(
        action in ["Accepted", "Fulfilled", "Rejected", "Decline", "Cancelled"],
        "Invalid emergency action",
    )

    # 2. Validate authenticated user

    require(
        actor.is_authenticated and actor.is_active and not actor.is_superuser,
        "Unauthorized emergency action",
    )

    # 3. Lock emergency request

    r = EmergencyBloodRequest.objects.select_for_update().get(pk=r.pk)

    current_time = timezone.now()

    require(r.status in ["Pending", "Accepted"], "Emergency request is already closed")

    require(r.required_units > 0, "Required units must be positive")

    require(r.required_datetime > current_time, "Emergency request has expired")

    blood_bank = None

    # 4. Role-based authorization

    if action in ["Accepted", "Fulfilled", "Rejected", "Decline"]:
        require(actor.role == "Blood_Bank", "Only blood banks can perform this action")

        blood_bank = BloodBank.objects.filter(
            user=actor, verification_status="Approved", user__is_active=True
        ).first()

        require(blood_bank is not None, "Blood bank is not approved or active")

    elif action == "Cancelled":
        require(
            actor.role == "Donor" and r.requester_id == actor.pk,
            "Only the request owner can cancel it",
        )

    if action in ("Accepted", "Decline"):
        require(r.status == "Pending", "Only pending requests can be accepted")

        require(r.assigned_blood_bank_id is None, "Request is already assigned")

        require(
            blood_bank.city.strip().casefold() == r.city.strip().casefold(),
            "Emergency request is outside your service city",
        )

        require(r.requester.is_active, "Requester account is inactive")
        require(
            not r.declined_banks.filter(pk=blood_bank.pk).exists(),
            "Your bank already declined this request.",
        )
        if action == "Decline":
            r.declined_banks.add(blood_bank)
            remaining = BloodBank.objects.filter(
                verification_status="Approved", user__is_active=True, city__iexact=r.city
            ).exclude(pk__in=r.declined_banks.values("pk"))
            if not remaining.exists():
                r.status = "Rejected"
                r.rejection_reason = "No participating bank in this city could accept the request."
                r.save(update_fields=["status", "rejection_reason"])
                notify(
                    r.requester,
                    "Emergency request rejected",
                    f"Request #{r.pk}. {r.rejection_reason}",
                )
            return r

        stock_record = (
            BloodStock.objects.select_for_update()
            .filter(
                blood_bank=blood_bank, blood_group=r.blood_group, blood_component=r.blood_component
            )
            .first()
        )

        require(
            stock_record is not None and stock_record.available_units >= r.required_units,
            "Insufficient stock to accept emergency request",
        )

        r.assigned_blood_bank = blood_bank

        r.accepted_by = actor

        r.accepted_date = current_time

        r.status = "Accepted"

        notification_message = (
            f"Emergency request #{r.pk} has been accepted by {blood_bank.bank_name}."
        )

    # 6. Fulfil emergency request

    elif action == "Fulfilled":
        require(r.status == "Accepted", "Only accepted requests can be fulfilled")

        require(
            r.assigned_blood_bank_id == blood_bank.pk,
            "Emergency request is not assigned to your bank",
        )

        require(physical_fulfilment_confirmed is True, "You must confirm physical blood fulfilment")

        fulfilment_remarks = (fulfilment_remarks or "").strip()

        require(
            10 <= len(fulfilment_remarks) <= 2000,
            "Enter fulfilment remarks between 10 and 2000 characters",
        )

        # Deduct physical stock atomically

        change(
            bank=blood_bank,
            g=r.blood_group,
            c=r.blood_component,
            delta=-r.required_units,
            kind="Issue",
            ref=r.pk,
        )

        r.physical_fulfilment_confirmed = True

        r.fulfilled_by = actor

        r.fulfilled_date = current_time

        r.fulfilment_remarks = fulfilment_remarks

        r.processed_by = actor

        r.processed_date = current_time

        r.status = "Fulfilled"

        notification_message = (
            f"Emergency request #{r.pk} has been fulfilled "
            f"by {blood_bank.bank_name}. "
            f"{r.required_units} unit(s) issued."
        )

    # 7. Reject emergency request

    elif action == "Rejected":
        require(r.status == "Accepted", "Only accepted requests can be rejected")

        require(
            r.assigned_blood_bank_id == blood_bank.pk,
            "Emergency request is not assigned to your bank",
        )

        rejection_reason = (rejection_reason or "").strip()

        require(
            5 <= len(rejection_reason) <= 1000,
            "Enter a rejection reason between 5 and 1000 characters",
        )

        r.rejection_reason = rejection_reason

        r.processed_by = actor

        r.processed_date = current_time

        r.status = "Rejected"

        notification_message = (
            f"Emergency request #{r.pk} has been rejected "
            f"by {blood_bank.bank_name}. "
            f"Reason: {rejection_reason}"
        )

    # 8. Cancel emergency request

    elif action == "Cancelled":
        require(r.status in ["Pending", "Accepted"], "Emergency request cannot be cancelled")

        r.processed_by = actor

        r.processed_date = current_time

        r.status = "Cancelled"

        notification_message = f"Emergency request #{r.pk} has been cancelled."

    # 9. Save updated request

    r.save()

    # 10. Notify requester

    notify(r.requester, f"Emergency request {r.status}", notification_message)

    # 11. Notify assigned blood bank

    if r.assigned_blood_bank_id:
        notify(r.assigned_blood_bank.user, f"Emergency request {r.status}", notification_message)

    return r


@transaction.atomic
def expire_emergency_requests():

    current_time = timezone.now()

    expired_requests = (
        EmergencyBloodRequest.objects.select_for_update()
        .filter(status__in=["Pending", "Accepted"], required_datetime__lte=current_time)
        .order_by("pk")
    )

    expired_count = 0

    for emergency_request in expired_requests:
        emergency_request.status = "Expired"

        emergency_request.processed_date = current_time

        emergency_request.processed_by = None

        emergency_request.save(update_fields=["status", "processed_date", "processed_by"])

        message = (
            f"Emergency request #{emergency_request.pk} "
            "has expired because its required time has passed."
        )

        notify(emergency_request.requester, "Emergency request expired", message)

        if emergency_request.assigned_blood_bank_id:
            notify(emergency_request.assigned_blood_bank.user, "Emergency request expired", message)

        expired_count += 1

    return expired_count


def get_exchange_actor_bank(actor):

    require(
        actor.is_authenticated
        and actor.is_active
        and actor.role == "Blood_Bank"
        and not actor.is_superuser,
        "Only authorized blood banks can perform exchanges",
    )

    blood_bank = BloodBank.objects.filter(
        user=actor, verification_status="Approved", user__is_active=True
    ).first()

    require(blood_bank is not None, "Blood bank is not approved or active")

    return blood_bank


def validate_exchange_details(r):

    require(
        r.requesting_bank_id is not None and r.receiving_bank_id is not None,
        "Both blood banks are required",
    )

    require(r.requesting_bank_id != r.receiving_bank_id, "A blood bank cannot exchange with itself")

    require(
        isinstance(r.required_units, int)
        and not isinstance(r.required_units, bool)
        and r.required_units > 0,
        "Required units must be positive",
    )

    require(
        isinstance(r.offered_units, int)
        and not isinstance(r.offered_units, bool)
        and r.offered_units > 0,
        "Offered units must be positive",
    )

    require(
        (r.required_blood_group, r.required_component)
        != (r.offered_blood_group, r.offered_component),
        "Required and offered blood must be different",
    )


def validate_exchange_stock(r):

    bank_ids = [r.requesting_bank_id, r.receiving_bank_id]

    locked_banks = list(
        BloodBank.objects.select_for_update().filter(pk__in=bank_ids).order_by("pk")
    )

    require(len(locked_banks) == 2, "Both blood banks must exist")

    for blood_bank in locked_banks:
        require(
            blood_bank.verification_status == "Approved" and blood_bank.user.is_active,
            "Both blood banks must be approved and active",
        )

    # Lock all four affected stock records
    # in a consistent order

    stock_keys = sorted(
        {
            (r.requesting_bank_id, r.offered_blood_group, r.offered_component),
            (r.requesting_bank_id, r.required_blood_group, r.required_component),
            (r.receiving_bank_id, r.offered_blood_group, r.offered_component),
            (r.receiving_bank_id, r.required_blood_group, r.required_component),
        }
    )

    bank_map = {blood_bank.pk: blood_bank for blood_bank in locked_banks}

    locked_stock = {}

    for bank_id, blood_group, component in stock_keys:
        stock_record = stock(bank_map[bank_id], blood_group, component)

        locked_stock[(bank_id, blood_group, component)] = stock_record

    offered_stock = locked_stock[(r.requesting_bank_id, r.offered_blood_group, r.offered_component)]

    required_stock = locked_stock[
        (r.receiving_bank_id, r.required_blood_group, r.required_component)
    ]

    require(
        offered_stock.available_units >= r.offered_units,
        "Requesting bank has insufficient offered stock",
    )

    require(
        required_stock.available_units >= r.required_units,
        "Receiving bank has insufficient required stock",
    )

    return locked_stock


@transaction.atomic
def create_exchange_request(r, actor):

    requesting_bank = get_exchange_actor_bank(actor)

    require(r.pk is None, "Exchange request already exists")

    r.requesting_bank = requesting_bank

    validate_exchange_details(r)

    receiving_bank = BloodBank.objects.filter(
        pk=r.receiving_bank_id, verification_status="Approved", user__is_active=True
    ).first()

    require(receiving_bank is not None, "Receiving blood bank is not approved or active")

    offered_stock = (
        BloodStock.objects.select_for_update()
        .filter(
            blood_bank=requesting_bank,
            blood_group=r.offered_blood_group,
            blood_component=r.offered_component,
        )
        .first()
    )

    require(
        offered_stock is not None and offered_stock.available_units >= r.offered_units,
        "Insufficient offered stock",
    )

    r.status = "Pending"

    r.requester_confirmed = False

    r.receiver_confirmed = False

    r.full_clean()

    r.save()

    notify(
        requesting_bank.user,
        "Exchange request submitted",
        f"Exchange #{r.pk} submitted successfully.",
    )

    notify(
        receiving_bank.user,
        "New blood exchange request",
        (f"{requesting_bank.bank_name} submitted exchange #{r.pk}. Sign in to review."),
    )

    return r


@transaction.atomic
def exchange(
    r, actor, action, physical_exchange_confirmed=False, rejection_reason="", cancellation_reason=""
):

    # 1. Validate action

    require(
        action in ["Approved", "Rejected", "In_Transit", "Cancelled", "Confirm"],
        "Invalid exchange action",
    )

    # 2. Validate actor

    actor_bank = get_exchange_actor_bank(actor)

    # 3. Lock exchange request

    r = BloodExchangeRequest.objects.select_for_update().get(pk=r.pk)

    a = r.requesting_bank

    b = r.receiving_bank

    require(actor_bank.pk in [a.pk, b.pk], "Your bank is not a participant in this exchange")

    require(
        r.status not in ["Completed", "Rejected", "Cancelled"], "Exchange request is already closed"
    )

    validate_exchange_details(r)

    current_time = timezone.now()

    # 4. Approve exchange

    if action == "Approved":
        require(r.status == "Pending", "Only pending exchanges can be approved")

        require(actor_bank.pk == b.pk, "Only the receiving bank can approve")

        validate_exchange_stock(r)

        r.status = "Approved"

        r.approved_date = current_time

        r.approved_by = actor

        message = f"Exchange #{r.pk} has been approved by {b.bank_name}."

    # 5. Reject exchange

    elif action == "Rejected":
        require(r.status == "Pending", "Only pending exchanges can be rejected")

        require(actor_bank.pk == b.pk, "Only the receiving bank can reject")

        rejection_reason = (rejection_reason or "").strip()

        require(
            5 <= len(rejection_reason) <= 1000,
            "Enter a rejection reason between 5 and 1000 characters",
        )

        r.status = "Rejected"

        r.rejection_reason = rejection_reason

        r.processed_by = actor

        r.processed_date = current_time

        message = f"Exchange #{r.pk} has been rejected. Reason: {rejection_reason}"

    # 6. Initiate physical exchange

    elif action == "In_Transit":
        require(r.status == "Approved", "Only approved exchanges can enter transit")

        validate_exchange_stock(r)

        r.status = "In_Transit"

        r.transit_date = current_time

        r.transit_by = actor

        message = f"Exchange #{r.pk} is now in transit."

    # 7. Cancel exchange

    elif action == "Cancelled":
        require(r.status in ["Pending", "Approved"], "Exchange cannot be cancelled at this stage")

        if r.status == "Pending":
            require(actor_bank.pk == a.pk, "Only the requesting bank can cancel a pending exchange")

        cancellation_reason = (cancellation_reason or "").strip()

        require(
            5 <= len(cancellation_reason) <= 1000,
            "Enter a cancellation reason between 5 and 1000 characters",
        )

        r.status = "Cancelled"

        r.cancellation_reason = cancellation_reason

        r.processed_by = actor

        r.processed_date = current_time

        message = f"Exchange #{r.pk} has been cancelled. Reason: {cancellation_reason}"

    # 8. Confirm physical exchange

    elif action == "Confirm":
        require(r.status == "In_Transit", "Only in-transit exchanges can be confirmed")

        require(physical_exchange_confirmed is True, "You must confirm physical blood exchange")

        if actor_bank.pk == a.pk:
            require(not r.requester_confirmed, "Requesting bank has already confirmed")

            r.requester_confirmed = True

            r.requester_confirmed_date = current_time

        else:
            require(not r.receiver_confirmed, "Receiving bank has already confirmed")

            r.receiver_confirmed = True

            r.receiver_confirmed_date = current_time

        # Both banks must confirm

        if r.requester_confirmed and r.receiver_confirmed:
            # Revalidate stock before final transfer

            validate_exchange_stock(r)

            # Prevent duplicate stock settlement

            require(
                not BloodStockTransaction.objects.filter(
                    reference_id=r.pk, transaction_type__in=["Exchange_In", "Exchange_Out"]
                ).exists(),
                "Exchange stock transfer already exists",
            )

            # 9. Perform all four stock transactions

            affected_stock = [
                # Requesting bank sends offered blood
                change(
                    a,
                    r.offered_blood_group,
                    r.offered_component,
                    -r.offered_units,
                    "Exchange_Out",
                    r.pk,
                    check_alert=False,
                ),
                # Receiving bank receives offered blood
                change(
                    b,
                    r.offered_blood_group,
                    r.offered_component,
                    r.offered_units,
                    "Exchange_In",
                    r.pk,
                    check_alert=False,
                ),
                # Receiving bank sends required blood
                change(
                    b,
                    r.required_blood_group,
                    r.required_component,
                    -r.required_units,
                    "Exchange_Out",
                    r.pk,
                    check_alert=False,
                ),
                # Requesting bank receives required blood
                change(
                    a,
                    r.required_blood_group,
                    r.required_component,
                    r.required_units,
                    "Exchange_In",
                    r.pk,
                    check_alert=False,
                ),
            ]

            # 10. Check final stock alerts

            affected_ids = {record.pk for record in affected_stock}

            final_records = (
                BloodStock.objects.select_for_update().filter(pk__in=affected_ids).order_by("pk")
            )

            for stock_record in final_records:
                check_stock_alert(stock_record)

            # 11. Mark exchange completed

            r.status = "Completed"

            r.completed_date = current_time

            r.processed_by = actor

            r.processed_date = current_time

            message = (
                f"Exchange #{r.pk} completed successfully. "
                "Both banks confirmed and stock was updated."
            )

        else:
            message = (
                f"{actor_bank.bank_name} confirmed "
                f"exchange #{r.pk}. "
                "Waiting for the other bank to confirm."
            )

    # 12. Save exchange

    r.save()

    # 13. Notify both banks

    notify(a.user, "Blood exchange update", message)

    notify(b.user, "Blood exchange update", message)

    return r


def is_camp_admin(actor):

    return (
        actor.is_authenticated and actor.is_active and (actor.is_superuser or actor.role == "Admin")
    )


def camp_schedule(camp):

    start = timezone.make_aware(
        datetime.combine(camp.camp_date, camp.start_time), timezone.get_current_timezone()
    )

    end = timezone.make_aware(
        datetime.combine(camp.camp_date, camp.end_time), timezone.get_current_timezone()
    )

    return start, end


def camp_registration_open(camp):

    start, end = camp_schedule(camp)

    return camp.status == "Upcoming" and timezone.now() < start


def notify_camp_admins(title, message):

    from django.db.models import Q

    admins = User.objects.filter(Q(role="Admin") | Q(is_superuser=True), is_active=True)

    for admin in admins:
        notify(admin, title, message)


def notify_camp_members(camp, title, message, statuses=("Approved",)):

    bank_user_ids = CampCollaboration.objects.filter(camp=camp, status__in=statuses).values_list(
        "blood_bank__user_id", flat=True
    )

    volunteer_user_ids = VolunteerParticipation.objects.filter(
        camp=camp, status__in=statuses
    ).values_list("volunteer__user_id", flat=True)

    user_ids = set(bank_user_ids) | set(volunteer_user_ids)

    users = User.objects.filter(pk__in=user_ids, is_active=True)

    for user in users:
        notify(user, title, message)


@transaction.atomic
def update_camp_status(camp, action, actor):

    require(is_camp_admin(actor), "Only admin can update camp status")

    camp = DonationCamp.objects.select_for_update().get(pk=camp.pk)

    require(camp.status == "Upcoming", "Only upcoming camps can be updated")

    start, end = camp_schedule(camp)

    current_time = timezone.now()

    if action == "Cancel":
        require(current_time < start, "Camp cannot be cancelled after it starts")

        notify_camp_members(
            camp,
            "Donation Camp Cancelled",
            (f'Donation camp "{camp.camp_name}" has been cancelled.'),
            statuses=("Pending", "Approved"),
        )

        CampCollaboration.objects.filter(camp=camp, status__in=["Pending", "Approved"]).update(
            status="Cancelled", processed_by=actor, processed_date=current_time
        )

        VolunteerParticipation.objects.filter(camp=camp, status__in=["Pending", "Approved"]).update(
            status="Cancelled", processed_by=actor, processed_date=current_time
        )

        camp.status = "Cancelled"

    elif action == "Complete":
        require(current_time >= end, "Camp cannot be completed before its scheduled end time")

        notify_camp_members(
            camp,
            "Donation Camp Completed",
            (f'Donation camp "{camp.camp_name}" has been marked as completed.'),
            statuses=("Approved", "Participated"),
        )

        notify_camp_members(
            camp,
            "Camp registration closed",
            (
                f'Your pending request for "{camp.camp_name}" '
                "was closed because the camp has completed."
            ),
            statuses=("Pending",),
        )

        # Close unresolved pending requests

        CampCollaboration.objects.filter(camp=camp, status="Pending").update(
            status="Cancelled", processed_by=actor, processed_date=current_time
        )

        VolunteerParticipation.objects.filter(camp=camp, status="Pending").update(
            status="Cancelled", processed_by=actor, processed_date=current_time
        )

        camp.status = "Completed"

    else:
        raise ValidationError("Invalid camp action")

    camp.save(update_fields=["status"])

    return camp


@transaction.atomic
def request_camp_participation(camp, actor, action):

    require(
        actor.is_authenticated and actor.is_active and not actor.is_superuser,
        "Unauthorized camp request",
    )

    camp = DonationCamp.objects.select_for_update().get(pk=camp.pk)

    require(camp_registration_open(camp), "Camp registration is closed")

    # Blood bank collaboration

    if action == "Collaborate":
        require(actor.role == "Blood_Bank", "Only blood banks can collaborate")

        require(camp.collaboration_enabled, "Collaboration is disabled for this camp")

        blood_bank = BloodBank.objects.filter(
            user=actor, verification_status="Approved", user__is_active=True
        ).first()

        require(blood_bank is not None, "Blood bank is not approved or active")

        record, created = CampCollaboration.objects.get_or_create(camp=camp, blood_bank=blood_bank)

        require(created, "Collaboration request already exists")

        request_type = "Collaboration"

    # Volunteer participation

    elif action == "Participate":
        require(actor.role == "Volunteer", "Only volunteers can submit participation requests")

        volunteer = Volunteer.objects.filter(user=actor).first()

        require(volunteer is not None, "Volunteer profile not found")

        record, created = VolunteerParticipation.objects.get_or_create(
            camp=camp, volunteer=volunteer
        )

        require(created, "Participation request already exists")

        request_type = "Participation"

    else:
        raise ValidationError("Invalid camp request action")

    notify(
        actor,
        f"Camp {request_type} submitted",
        (f'Your request for "{camp.camp_name}" has been submitted and awaits admin approval.'),
    )

    notify_camp_admins(
        f"New camp {request_type.lower()} request",
        (f'A new {request_type.lower()} request has been submitted for "{camp.camp_name}".'),
    )

    return record


@transaction.atomic
def manage_camp_participation(record, actor, action, rejection_reason=""):

    require(
        action in ["Approve", "Reject", "Participated", "Cancel"], "Invalid participation action"
    )

    require(actor.is_authenticated and actor.is_active, "Unauthorized participation action")

    require(
        isinstance(record, (CampCollaboration, VolunteerParticipation)),
        "Invalid participation record",
    )

    # Lock parent camp before participation record

    camp = DonationCamp.objects.select_for_update().get(pk=record.camp_id)

    record = type(record).objects.select_for_update().get(pk=record.pk)

    is_collaboration = isinstance(record, CampCollaboration)

    if is_collaboration:
        recipient = record.blood_bank.user

    else:
        recipient = record.volunteer.user

    admin = is_camp_admin(actor)

    current_time = timezone.now()

    start, end = camp_schedule(camp)

    # 1. Authorization

    if action == "Cancel":
        require(admin or actor.pk == recipient.pk, "You cannot cancel this request")

    else:
        require(admin, "Only admin can perform this action")

    # 2. Approve request

    if action == "Approve":
        require(record.status == "Pending", "Only pending requests can be approved")

        require(camp_registration_open(camp), "Camp registration is closed")

        require(recipient.is_active, "Participant account is inactive")

        if is_collaboration:
            require(camp.collaboration_enabled, "Camp collaboration is disabled")

            require(
                record.blood_bank.verification_status == "Approved", "Blood bank is not approved"
            )

        record.status = "Approved"

        record.approval_date = current_time

        record.approved_by = actor

        message = f'Your request for "{camp.camp_name}" has been approved.'

    # 3. Reject request

    elif action == "Reject":
        require(record.status == "Pending", "Only pending requests can be rejected")

        rejection_reason = (rejection_reason or "").strip()

        require(
            5 <= len(rejection_reason) <= 1000,
            "Enter a rejection reason between 5 and 1000 characters",
        )

        record.status = "Rejected"

        record.rejection_reason = rejection_reason

        message = (
            f'Your request for "{camp.camp_name}" has been rejected. Reason: {rejection_reason}'
        )

    # 4. Record actual participation

    elif action == "Participated":
        require(
            record.status == "Approved", "Only approved participants can be marked participated"
        )

        require(
            camp.status in ["Upcoming", "Completed"],
            "Participation cannot be recorded for a cancelled camp",
        )

        require(current_time >= start, "Participation cannot be recorded before the camp starts")

        record.status = "Participated"

        record.participated_date = current_time

        message = f'Your participation in "{camp.camp_name}" has been recorded successfully.'

    # 5. Cancel request

    elif action == "Cancel":
        require(record.status in ["Pending", "Approved"], "This request cannot be cancelled")

        require(camp.status == "Upcoming", "Camp is already closed")

        require(current_time < start, "Request cannot be cancelled after the camp starts")

        record.status = "Cancelled"

        message = f'Your request for "{camp.camp_name}" has been cancelled.'

    # 6. Save audit information

    record.processed_by = actor

    record.processed_date = current_time

    record.save()

    # 7. Send notifications

    notify(recipient, f"Camp request {record.status}", message)

    if not admin:
        notify_camp_admins(
            "Camp request cancelled",
            (f'A participation or collaboration request for "{camp.camp_name}" was cancelled.'),
        )

    return record


def get_stock_summary(queryset):

    from django.db.models import Count, Q, Sum

    threshold = settings.BLOOD_LOW_STOCK_THRESHOLD

    summary = queryset.aggregate(
        total_records=Count("pk"),
        total_units=Sum("available_units", default=0),
        sufficient=Count("pk", filter=Q(available_units__gte=threshold)),
        low=Count("pk", filter=Q(available_units__gt=0, available_units__lt=threshold)),
        out_of_stock=Count("pk", filter=Q(available_units=0)),
    )

    return summary


def find_nearby_blood_banks(
    blood_group, blood_component, required_units, city="", latitude=None, longitude=None,
    bank_name="", radius=None,
):

    from django.db.models import Q

    banks = BloodBank.objects.filter(verification_status="Approved", user__is_active=True)
    if city:
        banks = banks.filter(city__iexact=city.strip())
    if bank_name:
        banks = banks.filter(Q(bank_name__icontains=bank_name) | Q(pincode=bank_name))

    # Count each branch once, even when several stock rows match.
    inventory = {}
    if blood_group or blood_component or required_units > 1:
        stocks = BloodStock.objects.filter(blood_bank__in=banks, available_units__gte=required_units)
        if blood_group:
            stocks = stocks.filter(blood_group=blood_group)
        if blood_component:
            stocks = stocks.filter(blood_component=blood_component)
        for stock in stocks.order_by("blood_group", "blood_component"):
            inventory.setdefault(stock.blood_bank_id, []).append(stock)
        banks = banks.filter(pk__in=inventory)

    results = []
    for blood_bank in banks:
        distance = calculate_distance(
            latitude, longitude, blood_bank.latitude, blood_bank.longitude
        )

        if radius and (distance is None or distance > radius):
            continue
        results.append(
            {
                "bank_id": blood_bank.pk,
                "bank_name": blood_bank.bank_name,
                "city": blood_bank.city,
                "state": blood_bank.state,
                "address": blood_bank.address,
                "stocks": inventory.get(blood_bank.pk, []),
                "pincode": blood_bank.pincode,
                "destination": (
                    f"{blood_bank.latitude},{blood_bank.longitude}" if distance is not None
                    else f"{blood_bank.bank_name}, {blood_bank.address}, {blood_bank.city}"
                ),
                "distance": distance,
            }
        )

    results.sort(
        key=lambda item: (
            item["distance"] is None,
            (item["distance"] if item["distance"] is not None else float("inf")),
            item["bank_name"].lower(),
            item["bank_id"],
        )
    )

    return results
