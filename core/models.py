from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models


def choices(s):
    return [(x, x.replace("_", " ")) for x in s.split("|")]


GROUP = choices("A+|A-|B+|B-|AB+|AB-|O+|O-")
COMPONENT = choices("Whole_Blood|RBC|Plasma|Platelets")


def group():
    return models.CharField(max_length=3, choices=GROUP)


def component():
    return models.CharField(max_length=20, choices=COMPONENT)


def status(s, default):
    return models.CharField(max_length=30, choices=choices(s), default=default)


def units():
    return models.PositiveIntegerField(validators=[MinValueValidator(1)])


def fk(to, **kw):
    return models.ForeignKey(to, on_delete=models.PROTECT, **kw)


class User(AbstractUser):
    email = models.EmailField(unique=True)
    mobile = models.CharField(max_length=20, blank=True)
    role = status("Admin|Blood_Bank|Donor|Volunteer", "Donor")
    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["username"]

    class Meta(AbstractUser.Meta):
        constraints = [
            models.UniqueConstraint(
                models.Value(1),
                condition=models.Q(is_active=True) & (models.Q(is_superuser=True) | models.Q(role="Admin")),
                name="one_active_bloodnet_admin",
            )
        ]


class Location(models.Model):
    address = models.TextField()

    city = models.CharField(max_length=100)

    state = models.CharField(max_length=100, blank=True, default="")

    pincode = models.CharField(max_length=10, blank=True, default="")

    latitude = models.FloatField(
        null=True, blank=True, validators=[MinValueValidator(-90), MaxValueValidator(90)]
    )

    longitude = models.FloatField(
        null=True, blank=True, validators=[MinValueValidator(-180), MaxValueValidator(180)]
    )

    class Meta:
        abstract = True


class BloodBank(Location):
    user = models.OneToOneField(User, on_delete=models.PROTECT)
    bank_name = models.CharField(max_length=150)
    license_number = models.CharField(max_length=100, unique=True)
    contact_person = models.CharField(max_length=100)
    state = models.CharField(max_length=100)
    verification_status = status("Pending|Approved|Rejected", "Pending")

    def __str__(self):
        return self.bank_name


class Donor(Location):
    user = models.OneToOneField(User, on_delete=models.PROTECT)
    blood_group = group()
    date_of_birth = models.DateField(null=True, blank=True)
    gender = models.CharField(max_length=30, blank=True)
    last_donation_date = models.DateField(null=True, blank=True)
    availability_status = status("Available|Unavailable", "Available")

    def __str__(self):
        return self.user.get_full_name() or self.user.email


class Volunteer(Location):
    user = models.OneToOneField(User, on_delete=models.PROTECT)
    availability_status = status("Available|Unavailable", "Available")

    def __str__(self):
        return self.user.email


class BloodStock(models.Model):
    blood_bank = fk(BloodBank)

    blood_group = group()

    blood_component = component()

    available_units = models.PositiveIntegerField(default=0)

    updated_date = models.DateTimeField(auto_now=True)

    alert_state = models.CharField(
        max_length=20, choices=choices("Sufficient|Low|Out_of_Stock"), default="Sufficient"
    )

    @property
    def stock_status(self):

        threshold = settings.BLOOD_LOW_STOCK_THRESHOLD

        if self.available_units == 0:
            return "Out_of_Stock"

        if self.available_units < threshold:
            return "Low"

        return "Sufficient"

    @property
    def stock_status_label(self):

        labels = {
            "Sufficient": "Sufficient Stock",
            "Low": "Low Stock",
            "Out_of_Stock": "Out of Stock",
        }

        return labels[self.stock_status]

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["blood_bank", "blood_group", "blood_component"], name="unique_stock"
            )
        ]

    def __str__(self):

        return (
            f"{self.blood_bank.bank_name} - "
            f"{self.blood_group} - "
            f"{self.get_blood_component_display()}"
        )


class BloodStockTransaction(models.Model):
    blood_bank = fk(BloodBank)
    blood_stock = fk(BloodStock)
    transaction_type = status("Donation|Issue|Exchange_In|Exchange_Out|Adjustment", "Adjustment")
    units = models.IntegerField()
    reference_id = models.PositiveIntegerField(null=True)
    transaction_date = models.DateTimeField(auto_now_add=True)
    remarks = models.TextField(blank=True)


class DonationCamp(Location):
    camp_name = models.CharField(max_length=150)
    description = models.TextField()
    camp_date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    created_by = fk(User)
    collaboration_enabled = models.BooleanField(default=True)
    status = status("Upcoming|Completed|Cancelled", "Upcoming")

    def __str__(self):
        return self.camp_name


class Donation(models.Model):
    donor = fk(Donor)

    blood_bank = fk(BloodBank)

    camp = fk(DonationCamp, null=True, blank=True)

    donation_reference = models.CharField(max_length=100, null=True, blank=True)

    donation_date = models.DateField()

    blood_group = group()

    donated_units = units()

    receipt_file = models.FileField(upload_to="receipts/", blank=True)

    verification_status = status("Pending|Verified|Rejected", "Pending")

    verified_by = fk(User, null=True, blank=True)

    verified_date = models.DateTimeField(null=True, blank=True)

    rejection_reason = models.TextField(blank=True, default="")
    stock_processed = models.BooleanField(default=False)

    stock_processed_date = models.DateTimeField(null=True, blank=True)

    stock_processed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="processed_donations",
    )

    processing_remarks = models.TextField(blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["blood_bank", "donation_reference"], name="unique_bank_donation_reference"
            )
        ]

    def __str__(self):

        return self.donation_reference or f"Donation #{self.pk}"


class BloodSavingsAccount(models.Model):
    donor = models.OneToOneField(Donor, on_delete=models.PROTECT)

    account_number = models.CharField(max_length=40, unique=True)

    total_credits = models.PositiveIntegerField(default=0)

    redeemed_credits = models.PositiveIntegerField(default=0)

    reserved_credits = models.PositiveIntegerField(default=0)

    created_date = models.DateTimeField(auto_now_add=True)

    @property
    def available_credits(self):

        return self.total_credits - self.redeemed_credits - self.reserved_credits

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    total_credits__gte=(models.F("redeemed_credits") + models.F("reserved_credits"))
                ),
                name="savings_valid_credit_balance",
            )
        ]


def generate_redemption_reference():

    return f"BN-RDM-{uuid4().hex.upper()}"


class BloodRedemption(models.Model):
    account = fk(BloodSavingsAccount)

    blood_bank = fk(BloodBank)

    authorization_reference = models.CharField(
        max_length=50, unique=True, default=generate_redemption_reference, editable=False
    )

    recipient_name = models.CharField(max_length=150)

    hospital_name = models.CharField(max_length=150)

    blood_group = group()

    blood_component = component()

    required_units = units()

    credits_used = models.PositiveIntegerField(default=0)

    request_date = models.DateTimeField(auto_now_add=True)

    status = status("Pending_Issuance|Issued|Cancelled|Rejected", "Pending_Issuance")

    issued_date = models.DateTimeField(null=True, blank=True)

    medical_checks = models.TextField(blank=True)

    # New issuance confirmation fields

    physical_issuance_confirmed = models.BooleanField(default=False)

    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="issued_redemptions",
    )

    # Rejection details

    rejection_reason = models.TextField(blank=True, default="")

    # Final action audit fields

    processed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="processed_redemptions",
    )

    processed_date = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(required_units__gt=0), name="redemption_positive_required_units"
            ),
            models.CheckConstraint(
                condition=models.Q(credits_used__gt=0), name="redemption_positive_credits"
            ),
            models.CheckConstraint(
                condition=models.Q(credits_used=models.F("required_units")),
                name="redemption_matching_credit_units",
            ),
        ]

    def __str__(self):

        return self.authorization_reference or f"Redemption #{self.pk}"


class BloodCreditTransaction(models.Model):
    account = fk(BloodSavingsAccount)

    donation = models.OneToOneField(Donation, on_delete=models.PROTECT, null=True, blank=True)

    redemption = fk(BloodRedemption, null=True, blank=True)

    transaction_type = status("Credit|Reserve|Redeem|Release", "Credit")

    credits = units()

    transaction_date = models.DateTimeField(auto_now_add=True)

    remarks = models.TextField(blank=True)

    class Meta:
        constraints = [
            # 1. Credits must be greater than zero
            models.CheckConstraint(
                condition=models.Q(credits__gt=0), name="credit_transaction_positive_amount"
            ),
            # 2. Validate transaction reference
            models.CheckConstraint(
                condition=(
                    models.Q(
                        transaction_type="Credit", donation__isnull=False, redemption__isnull=True
                    )
                    | models.Q(
                        transaction_type__in=["Reserve", "Redeem", "Release"],
                        donation__isnull=True,
                        redemption__isnull=False,
                    )
                ),
                name="credit_transaction_valid_reference",
            ),
            # 3. Only one reservation per redemption
            models.UniqueConstraint(
                fields=["redemption"],
                condition=models.Q(transaction_type="Reserve"),
                name="unique_redemption_reservation",
            ),
            # 4. Only one final settlement per redemption
            models.UniqueConstraint(
                fields=["redemption"],
                condition=models.Q(transaction_type__in=["Redeem", "Release"]),
                name="unique_redemption_settlement",
            ),
        ]


class EmergencyBloodRequest(models.Model):
    declined_banks = models.ManyToManyField(
        BloodBank, blank=True, related_name="declined_emergencies"
    )

    requester = fk(User)
    callback_number = models.CharField(
        "Contact phone (optional)",
        max_length=16,
        blank=True,
        validators=[
            RegexValidator(r"^\+?[0-9]{7,15}$", "Enter 7 to 15 digits, optionally starting with +.")
        ],
        help_text="Only enter a number you have permission to share with the bank that accepts this request.",
    )

    patient_name = models.CharField(max_length=150)

    hospital_name = models.CharField(max_length=150)

    blood_group = group()

    blood_component = component()

    required_units = units()

    location = models.TextField()

    city = models.CharField(max_length=100)

    urgency_level = status("Urgent|Critical|Routine", "Urgent")

    required_datetime = models.DateTimeField()

    assigned_blood_bank = fk(BloodBank, null=True, blank=True)

    request_date = models.DateTimeField(auto_now_add=True)

    status = status("Pending|Accepted|Fulfilled|Rejected|Cancelled|Expired", "Pending")

    # Acceptance audit

    accepted_date = models.DateTimeField(null=True, blank=True)

    accepted_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="accepted_emergency_requests",
    )

    # Physical fulfilment audit

    physical_fulfilment_confirmed = models.BooleanField(default=False)

    fulfilled_date = models.DateTimeField(null=True, blank=True)

    fulfilled_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="fulfilled_emergency_requests",
    )

    fulfilment_remarks = models.TextField(blank=True, default="")

    # Rejection audit

    rejection_reason = models.TextField(blank=True, default="")

    # Final processing audit

    processed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="processed_emergency_requests",
    )

    processed_date = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"Emergency #{self.pk} - {self.blood_group}"


class BloodExchangeRequest(models.Model):
    requesting_bank = fk(BloodBank, related_name="outgoing")

    receiving_bank = fk(BloodBank, related_name="incoming")

    required_blood_group = group()

    required_component = component()

    required_units = units()

    offered_blood_group = group()

    offered_component = component()

    offered_units = units()

    request_date = models.DateTimeField(auto_now_add=True)

    approved_date = models.DateTimeField(null=True, blank=True)

    completed_date = models.DateTimeField(null=True, blank=True)

    status = status("Pending|Approved|In_Transit|Completed|Rejected|Cancelled", "Pending")

    requester_confirmed = models.BooleanField(default=False)

    receiver_confirmed = models.BooleanField(default=False)

    # Approval audit

    approved_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_blood_exchanges",
    )

    # Transit audit

    transit_date = models.DateTimeField(null=True, blank=True)

    transit_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="initiated_blood_exchanges",
    )

    # Physical exchange confirmation audit

    requester_confirmed_date = models.DateTimeField(null=True, blank=True)

    receiver_confirmed_date = models.DateTimeField(null=True, blank=True)

    # Rejection and cancellation audit

    rejection_reason = models.TextField(blank=True, default="")

    cancellation_reason = models.TextField(blank=True, default="")

    processed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="processed_blood_exchanges",
    )

    processed_date = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(requesting_bank=models.F("receiving_bank")),
                name="exchange_distinct_banks",
            ),
            models.CheckConstraint(
                condition=models.Q(required_units__gt=0), name="exchange_positive_required_units"
            ),
            models.CheckConstraint(
                condition=models.Q(offered_units__gt=0), name="exchange_positive_offered_units"
            ),
            models.CheckConstraint(
                condition=~models.Q(
                    required_blood_group=models.F("offered_blood_group"),
                    required_component=models.F("offered_component"),
                ),
                name="exchange_distinct_blood_types",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(status="Completed")
                    | models.Q(
                        requester_confirmed=True,
                        receiver_confirmed=True,
                        completed_date__isnull=False,
                    )
                ),
                name="exchange_valid_completion",
            ),
        ]

    def __str__(self):

        return f"Blood Exchange #{self.pk}"


class CampCollaboration(models.Model):
    camp = fk(DonationCamp)

    blood_bank = fk(BloodBank)

    request_date = models.DateTimeField(auto_now_add=True)

    approval_date = models.DateTimeField(null=True, blank=True)

    status = status("Pending|Approved|Rejected|Participated|Cancelled", "Pending")

    approved_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_camp_collaborations",
    )

    participated_date = models.DateTimeField(null=True, blank=True)

    processed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="processed_camp_collaborations",
    )

    processed_date = models.DateTimeField(null=True, blank=True)

    rejection_reason = models.TextField(blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["camp", "blood_bank"], name="unique_collaboration")
        ]

    def __str__(self):

        return f"{self.blood_bank.bank_name} - {self.camp.camp_name}"


class VolunteerParticipation(models.Model):
    camp = fk(DonationCamp)

    volunteer = fk(Volunteer)

    request_date = models.DateTimeField(auto_now_add=True)

    status = status("Pending|Approved|Rejected|Participated|Cancelled", "Pending")

    approval_date = models.DateTimeField(null=True, blank=True)

    approved_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_volunteer_participations",
    )

    participated_date = models.DateTimeField(null=True, blank=True)

    processed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="processed_volunteer_participations",
    )

    processed_date = models.DateTimeField(null=True, blank=True)

    rejection_reason = models.TextField(blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["camp", "volunteer"], name="unique_participation")
        ]

    def __str__(self):

        return f"{self.volunteer.user.email} - {self.camp.camp_name}"


class Notification(models.Model):
    user = fk(User)
    title = models.CharField(max_length=150)
    message = models.TextField()
    notification_type = models.CharField(max_length=50, default="Update")
    created_date = models.DateTimeField(auto_now_add=True)
    is_read = models.BooleanField(default=False)


class DemoAdminRecovery(models.Model):
    """Remember consumed recovery passwords across restarts and password changes."""

    password_hash = models.CharField(max_length=128, editable=False)
    used_at = models.DateTimeField(auto_now_add=True)


class AdminEmailChange(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    state = models.JSONField(default=dict)
