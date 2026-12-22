from datetime import time, timedelta
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.analytics import get_admin_analytics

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
from .services import (
    change,
    create_donation,
    create_emergency_request,
    create_exchange_request,
    emergency,
    exchange,
    expire_emergency_requests,
    manage_camp_participation,
    redeem,
    request_camp_participation,
    reserve,
    update_camp_status,
    verify,
)


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", BLOOD_CREDITS_PER_DONATION=1
)
class WorkflowTests(TestCase):
    def setUp(self):

        # Create Blood Bank user

        self.bank_user = User.objects.create_user(
            username="bank",
            email="bank@example.invalid",
            password="test-password",
            role="Blood_Bank",
            is_active=True,
        )

        # Create approved Blood Bank

        self.b = BloodBank.objects.create(
            user=self.bank_user,
            bank_name="Demo Blood Bank",
            license_number="DEMO-001",
            contact_person="Demo Manager",
            address="Demo Address",
            city="Lucknow",
            state="Uttar Pradesh",
            verification_status="Approved",
        )

        # Create Donor user

        self.donor_user = User.objects.create_user(
            username="donor",
            email="donor@example.invalid",
            password="test-password",
            role="Donor",
            is_active=True,
        )

        # Create Donor profile

        self.d = Donor.objects.create(
            user=self.donor_user,
            blood_group="O+",
            address="Demo Address",
            city="Lucknow",
            state="Uttar Pradesh",
        )

        # Create Blood Savings Account

        self.a = BloodSavingsAccount.objects.create(donor=self.d, account_number="TEST-001")

    # Helper: Create and verify donation

    def create_verified_donation(self):

        donation = Donation.objects.create(
            donor=self.d,
            blood_bank=self.b,
            donation_reference="DON-TEST-001",
            donation_date=timezone.localdate(),
            blood_group="O+",
            donated_units=1,
        )

        verify(donation, self.bank_user, True)

        self.a.refresh_from_db()

        return donation

    # Helper: Create redemption request

    def create_redemption(self):

        self.create_verified_donation()

        change(self.b, "O+", "RBC", 2, "Adjustment")

        redemption = BloodRedemption(
            account=self.a,
            blood_bank=self.b,
            recipient_name="Demo Recipient",
            hospital_name="Demo Hospital",
            blood_group="O+",
            blood_component="RBC",
            required_units=1,
        )

        reserve(r=redemption, actor=self.donor_user)

        self.a.refresh_from_db()

        return redemption

    def test_authorization_reference_generation(self):

        redemption = self.create_redemption()

        redemption.refresh_from_db()

        self.assertIsNotNone(redemption.authorization_reference)

        self.assertRegex(redemption.authorization_reference, r"^BN-RDM-[A-F0-9]{32}$")

    def test_unique_authorization_references(self):

        first = BloodRedemption()

        second = BloodRedemption()

        self.assertNotEqual(first.authorization_reference, second.authorization_reference)

    def test_unauthorized_reservation(self):

        self.create_verified_donation()

        change(self.b, "O+", "RBC", 2, "Adjustment")

        another_donor = User.objects.create_user(
            username="another-donor",
            email="another@example.invalid",
            password="test-password",
            role="Donor",
            is_active=True,
        )

        redemption = BloodRedemption(
            account=self.a,
            blood_bank=self.b,
            recipient_name="Demo Recipient",
            hospital_name="Demo Hospital",
            blood_group="O+",
            blood_component="RBC",
            required_units=1,
        )

        with self.assertRaises(ValidationError):
            reserve(r=redemption, actor=another_donor)

        self.a.refresh_from_db()

        self.assertEqual(self.a.reserved_credits, 0)

        self.assertEqual(self.a.available_credits, 1)

        self.assertEqual(BloodRedemption.objects.count(), 0)

    # Helper: Get current stock

    def get_stock_units(self):

        return BloodStock.objects.get(
            blood_bank=self.b, blood_group="O+", blood_component="RBC"
        ).available_units

    # Test 1: Prevent negative stock

    def test_stock_correction_requires_reason_and_preserves_history(self):
        from .models import BloodStockTransaction

        self.client.force_login(self.bank_user)
        change(self.b, "O+", "RBC", 3, "Adjustment")
        url = "/records/stock/new/"
        data = dict(blood_group="O+", blood_component="RBC", operation="remove", available_units=2)
        self.assertContains(self.client.post(url, data), "Explain why")
        self.assertEqual(self.get_stock_units(), 3)
        data["reason"] = "Expired units"
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(self.get_stock_units(), 1)
        self.assertContains(self.client.post(url, data), "Insufficient stock")
        self.assertEqual(
            BloodStockTransaction.objects.filter(
                blood_bank=self.b, units=-2, remarks="Expired units"
            ).count(),
            1,
        )

    def test_negative_stock(self):

        with self.assertRaises(ValidationError):
            change(self.b, "O+", "RBC", -1, "Issue")

    # Test 2: Prevent duplicate credit allocation

    def test_credit_allocation_once(self):

        donation = self.create_verified_donation()

        self.assertEqual(self.a.total_credits, 1)

        with self.assertRaises(ValidationError):
            verify(donation, self.bank_user, True)

        self.a.refresh_from_db()

        self.assertEqual(self.a.total_credits, 1)

        self.assertEqual(
            BloodCreditTransaction.objects.filter(
                donation=donation, transaction_type="Credit"
            ).count(),
            1,
        )

    # Test 3: Credit reservation

    def test_credit_reservation(self):

        redemption = self.create_redemption()

        self.assertEqual(redemption.status, "Pending_Issuance")

        self.assertEqual(self.a.total_credits, 1)
        self.assertEqual(self.a.reserved_credits, 1)
        self.assertEqual(self.a.redeemed_credits, 0)
        self.assertEqual(self.a.available_credits, 0)

        self.assertEqual(self.get_stock_units(), 2)

        self.assertTrue(
            BloodCreditTransaction.objects.filter(
                redemption=redemption, transaction_type="Reserve", credits=1
            ).exists()
        )

    # Test 4: Successful physical issuance

    def test_successful_redemption(self):

        redemption = self.create_redemption()

        redeem(
            r=redemption,
            actor=self.bank_user,
            action="Issued",
            checks="Demo medical checks and issuance confirmed.",
            physical_issuance_confirmed=True,
        )

        self.a.refresh_from_db()
        redemption.refresh_from_db()

        self.assertEqual(redemption.status, "Issued")

        self.assertIsNotNone(redemption.issued_date)

        self.assertEqual(self.a.reserved_credits, 0)
        self.assertEqual(self.a.redeemed_credits, 1)
        self.assertEqual(self.a.available_credits, 0)

        self.assertEqual(self.get_stock_units(), 1)

        self.assertTrue(
            BloodCreditTransaction.objects.filter(
                redemption=redemption, transaction_type="Redeem", credits=1
            ).exists()
        )

    # Test 5: Reject redemption and release credits

    def test_redemption_rejection(self):

        redemption = self.create_redemption()

        redeem(
            r=redemption,
            actor=self.bank_user,
            action="Rejected",
            rejection_reason="Recipient medical eligibility requirements not satisfied.",
        )

        self.a.refresh_from_db()
        redemption.refresh_from_db()

        self.assertEqual(redemption.status, "Rejected")

        self.assertEqual(self.a.reserved_credits, 0)
        self.assertEqual(self.a.redeemed_credits, 0)
        self.assertEqual(self.a.available_credits, 1)

        self.assertEqual(self.get_stock_units(), 2)

        self.assertTrue(
            BloodCreditTransaction.objects.filter(
                redemption=redemption, transaction_type="Release", credits=1
            ).exists()
        )

    # Test 6: Donor cancellation

    def test_redemption_cancellation(self):

        redemption = self.create_redemption()

        redeem(r=redemption, actor=self.donor_user, action="Cancelled")

        self.a.refresh_from_db()
        redemption.refresh_from_db()

        self.assertEqual(redemption.status, "Cancelled")

        self.assertEqual(self.a.reserved_credits, 0)
        self.assertEqual(self.a.redeemed_credits, 0)
        self.assertEqual(self.a.available_credits, 1)

        self.assertEqual(self.get_stock_units(), 2)

    # Test 7: Prevent duplicate issuance

    def test_duplicate_redemption(self):

        redemption = self.create_redemption()

        redeem(
            r=redemption,
            actor=self.bank_user,
            action="Issued",
            checks="Demo medical checks and issuance confirmed.",
            physical_issuance_confirmed=True,
        )

        with self.assertRaises(ValidationError):
            redeem(
                r=redemption,
                actor=self.bank_user,
                action="Issued",
                checks="Demo medical checks and issuance confirmed.",
                physical_issuance_confirmed=True,
            )

        self.a.refresh_from_db()

        self.assertEqual(self.a.redeemed_credits, 1)
        self.assertEqual(self.get_stock_units(), 1)

    # Test 8: Prevent unauthorized issuance

    def test_unauthorized_issuance(self):

        redemption = self.create_redemption()

        with self.assertRaises(ValidationError):
            redeem(
                r=redemption,
                actor=self.donor_user,
                action="Issued",
                checks="Demo medical checks confirmed.",
            )

        self.a.refresh_from_db()
        redemption.refresh_from_db()

        self.assertEqual(redemption.status, "Pending_Issuance")

        self.assertEqual(self.a.reserved_credits, 1)
        self.assertEqual(self.a.redeemed_credits, 0)
        self.assertEqual(self.get_stock_units(), 2)

    # Test 9: Prevent issuance without medical checks

    def test_missing_medical_checks(self):

        redemption = self.create_redemption()

        with self.assertRaises(ValidationError):
            redeem(
                r=redemption,
                actor=self.bank_user,
                action="Issued",
                checks="",
                physical_issuance_confirmed=True,
            )

        self.a.refresh_from_db()
        redemption.refresh_from_db()

        self.assertEqual(redemption.status, "Pending_Issuance")

        self.assertEqual(self.a.reserved_credits, 1)
        self.assertEqual(self.get_stock_units(), 2)

    # Test 10: Insufficient stock during issuance

    def test_insufficient_stock_during_issuance(self):

        redemption = self.create_redemption()

        change(self.b, "O+", "RBC", -2, "Adjustment")

        with self.assertRaises(ValidationError):
            redeem(
                r=redemption,
                actor=self.bank_user,
                action="Issued",
                checks="Demo medical checks confirmed.",
                physical_issuance_confirmed=True,
            )

        self.a.refresh_from_db()
        redemption.refresh_from_db()

        self.assertEqual(redemption.status, "Pending_Issuance")

        self.assertEqual(self.a.reserved_credits, 1)
        self.assertEqual(self.a.redeemed_credits, 0)
        self.assertEqual(self.get_stock_units(), 0)

    def test_missing_physical_issuance_confirmation(self):

        redemption = self.create_redemption()

        with self.assertRaisesMessage(ValidationError, "You must confirm physical blood issuance."):
            redeem(
                r=redemption,
                actor=self.bank_user,
                action="Issued",
                checks="Demo medical eligibility checks completed.",
                physical_issuance_confirmed=False,
            )

        redemption.refresh_from_db()

        self.assertEqual(redemption.status, "Pending_Issuance")

        self.assertFalse(redemption.physical_issuance_confirmed)

        self.assertIsNone(redemption.issued_by_id)

        self.assertIsNone(redemption.issued_date)

    def test_missing_rejection_reason(self):

        redemption = self.create_redemption()

        with self.assertRaisesMessage(
            ValidationError, "Enter a rejection reason between 5 and 1000 characters."
        ):
            redeem(r=redemption, actor=self.bank_user, action="Rejected", rejection_reason="")

        redemption.refresh_from_db()

        self.assertEqual(redemption.status, "Pending_Issuance")

        self.assertEqual(redemption.rejection_reason, "")

        self.assertIsNone(redemption.processed_by_id)

    def test_successful_issuance_audit(self):

        redemption = self.create_redemption()

        redeem(
            r=redemption,
            actor=self.bank_user,
            action="Issued",
            checks="Demo medical eligibility checks completed.",
            physical_issuance_confirmed=True,
        )

        redemption.refresh_from_db()

        self.assertEqual(redemption.status, "Issued")

        self.assertTrue(redemption.physical_issuance_confirmed)

        self.assertEqual(redemption.issued_by_id, self.bank_user.pk)

        self.assertEqual(redemption.processed_by_id, self.bank_user.pk)

        self.assertIsNotNone(redemption.issued_date)

        self.assertIsNotNone(redemption.processed_date)

        self.assertEqual(redemption.issued_date, redemption.processed_date)

        self.assertEqual(redemption.rejection_reason, "")

    def test_redemption_rejection_audit(self):

        redemption = self.create_redemption()

        reason = "Recipient eligibility requirements not satisfied."

        redeem(r=redemption, actor=self.bank_user, action="Rejected", rejection_reason=reason)

        redemption.refresh_from_db()

        self.assertEqual(redemption.status, "Rejected")

        self.assertEqual(redemption.rejection_reason, reason)

        self.assertEqual(redemption.processed_by_id, self.bank_user.pk)

        self.assertIsNotNone(redemption.processed_date)

        self.assertFalse(redemption.physical_issuance_confirmed)

        self.assertIsNone(redemption.issued_by_id)

        self.assertIsNone(redemption.issued_date)

    def test_failed_issuance_preserves_balance(self):

        redemption = self.create_redemption()

        account = redemption.account

        account.refresh_from_db()

        stock = BloodStock.objects.get(
            blood_bank=redemption.blood_bank,
            blood_group=redemption.blood_group,
            blood_component=redemption.blood_component,
        )

        old_total = account.total_credits

        old_reserved = account.reserved_credits

        old_redeemed = account.redeemed_credits

        old_available = account.available_credits

        old_stock = stock.available_units

        old_transactions = BloodCreditTransaction.objects.filter(redemption=redemption).count()

        with self.assertRaisesMessage(ValidationError, "You must confirm physical blood issuance."):
            redeem(
                r=redemption,
                actor=self.bank_user,
                action="Issued",
                checks="Demo medical eligibility checks completed.",
                physical_issuance_confirmed=False,
            )

        account.refresh_from_db()

        stock.refresh_from_db()

        redemption.refresh_from_db()

        self.assertEqual(account.total_credits, old_total)

        self.assertEqual(account.reserved_credits, old_reserved)

        self.assertEqual(account.redeemed_credits, old_redeemed)

        self.assertEqual(account.available_credits, old_available)

        self.assertEqual(stock.available_units, old_stock)

        self.assertEqual(
            BloodCreditTransaction.objects.filter(redemption=redemption).count(), old_transactions
        )

        self.assertEqual(redemption.status, "Pending_Issuance")

    def assert_database_constraint(self, constraint_name, operation):

        with self.assertRaises(IntegrityError) as error:
            with transaction.atomic():
                operation()

        self.assertEqual(error.exception.__cause__.diag.constraint_name, constraint_name)

    def test_db_invalid_account_balance(self):

        redemption = self.create_redemption()

        account = redemption.account

        account.refresh_from_db()

        self.assert_database_constraint(
            "savings_valid_credit_balance",
            lambda: BloodSavingsAccount.objects.filter(pk=account.pk).update(
                reserved_credits=account.total_credits + 1
            ),
        )

    def test_db_zero_credit_transaction(self):

        redemption = self.create_redemption()

        credit_transaction = BloodCreditTransaction.objects.get(
            redemption=redemption, transaction_type="Reserve"
        )

        self.assert_database_constraint(
            "credit_transaction_positive_amount",
            lambda: BloodCreditTransaction.objects.filter(pk=credit_transaction.pk).update(
                credits=0
            ),
        )

    def test_db_credit_without_donation(self):

        redemption = self.create_redemption()

        self.assert_database_constraint(
            "credit_transaction_valid_reference",
            lambda: BloodCreditTransaction.objects.create(
                account=redemption.account,
                transaction_type="Credit",
                credits=1,
                donation=None,
                redemption=None,
            ),
        )

    def test_db_reservation_without_redemption(self):

        redemption = self.create_redemption()

        self.assert_database_constraint(
            "credit_transaction_valid_reference",
            lambda: BloodCreditTransaction.objects.create(
                account=redemption.account,
                transaction_type="Reserve",
                credits=1,
                donation=None,
                redemption=None,
            ),
        )

    def test_db_duplicate_reservation(self):

        redemption = self.create_redemption()

        self.assert_database_constraint(
            "unique_redemption_reservation",
            lambda: BloodCreditTransaction.objects.create(
                account=redemption.account,
                redemption=redemption,
                transaction_type="Reserve",
                credits=redemption.credits_used,
            ),
        )

        self.assertEqual(
            BloodCreditTransaction.objects.filter(
                redemption=redemption, transaction_type="Reserve"
            ).count(),
            1,
        )

    def test_db_duplicate_redeem_transaction(self):

        redemption = self.create_redemption()

        redeem(
            r=redemption,
            actor=self.bank_user,
            action="Issued",
            checks="Demo medical eligibility checks completed.",
            physical_issuance_confirmed=True,
        )

        self.assert_database_constraint(
            "unique_redemption_settlement",
            lambda: BloodCreditTransaction.objects.create(
                account=redemption.account,
                redemption=redemption,
                transaction_type="Redeem",
                credits=redemption.credits_used,
            ),
        )

    def test_db_release_after_redeem(self):

        redemption = self.create_redemption()

        redeem(
            r=redemption,
            actor=self.bank_user,
            action="Issued",
            checks="Demo medical eligibility checks completed.",
            physical_issuance_confirmed=True,
        )

        self.assert_database_constraint(
            "unique_redemption_settlement",
            lambda: BloodCreditTransaction.objects.create(
                account=redemption.account,
                redemption=redemption,
                transaction_type="Release",
                credits=redemption.credits_used,
            ),
        )

    def test_db_redeem_after_release(self):

        redemption = self.create_redemption()

        redeem(
            r=redemption,
            actor=self.bank_user,
            action="Rejected",
            rejection_reason="Recipient eligibility requirements not satisfied.",
        )

        self.assert_database_constraint(
            "unique_redemption_settlement",
            lambda: BloodCreditTransaction.objects.create(
                account=redemption.account,
                redemption=redemption,
                transaction_type="Redeem",
                credits=redemption.credits_used,
            ),
        )

    def test_db_zero_required_units(self):

        redemption = self.create_redemption()

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BloodRedemption.objects.filter(pk=redemption.pk).update(required_units=0)

    def test_db_zero_redemption_credits(self):

        redemption = self.create_redemption()

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BloodRedemption.objects.filter(pk=redemption.pk).update(credits_used=0)

    def test_db_mismatched_redemption_credits(self):

        redemption = self.create_redemption()

        self.assert_database_constraint(
            "redemption_matching_credit_units",
            lambda: BloodRedemption.objects.filter(pk=redemption.pk).update(
                credits_used=redemption.required_units + 1
            ),
        )

    def test_redemption_atomic_rollback(self):

        redemption = self.create_redemption()

        account = redemption.account

        account.refresh_from_db()

        stock = BloodStock.objects.get(
            blood_bank=redemption.blood_bank,
            blood_group=redemption.blood_group,
            blood_component=redemption.blood_component,
        )

        # Store initial database state

        old_total = account.total_credits

        old_reserved = account.reserved_credits

        old_redeemed = account.redeemed_credits

        old_available = account.available_credits

        old_stock = stock.available_units

        old_credit_transactions = BloodCreditTransaction.objects.filter(
            redemption=redemption
        ).count()

        old_stock_transactions = BloodStockTransaction.objects.filter(blood_stock=stock).count()

        # Simulate failure during credit ledger creation

        with patch(
            "core.services.BloodCreditTransaction.objects.create",
            side_effect=IntegrityError("Simulated credit ledger failure"),
        ) as mocked_create:
            with self.assertRaisesMessage(IntegrityError, "Simulated credit ledger failure"):
                redeem(
                    r=redemption,
                    actor=self.bank_user,
                    action="Issued",
                    checks="Demo medical eligibility checks completed.",
                    physical_issuance_confirmed=True,
                )

            mocked_create.assert_called_once()

        # Fetch actual database state after rollback

        account.refresh_from_db()

        stock.refresh_from_db()

        redemption.refresh_from_db()

        # Verify account rollback

        self.assertEqual(account.total_credits, old_total)

        self.assertEqual(account.reserved_credits, old_reserved)

        self.assertEqual(account.redeemed_credits, old_redeemed)

        self.assertEqual(account.available_credits, old_available)

        # Verify physical stock rollback

        self.assertEqual(stock.available_units, old_stock)

        # Verify credit ledger rollback

        self.assertEqual(
            BloodCreditTransaction.objects.filter(redemption=redemption).count(),
            old_credit_transactions,
        )

        # Verify stock ledger rollback

        self.assertEqual(
            BloodStockTransaction.objects.filter(blood_stock=stock).count(), old_stock_transactions
        )

        # Verify redemption status rollback

        self.assertEqual(redemption.status, "Pending_Issuance")

        self.assertFalse(redemption.physical_issuance_confirmed)

        self.assertIsNone(redemption.issued_by_id)

        self.assertIsNone(redemption.issued_date)

        self.assertIsNone(redemption.processed_by_id)

        self.assertIsNone(redemption.processed_date)

        # ==========================================

    # AUTHORIZATION CARD ACCESS TESTING
    # ==========================================

    # Helper: Generate redemption detail URL

    def get_redemption_detail_url(self, redemption):

        return reverse("detail", kwargs={"k": "redemptions", "pk": redemption.pk})

    # Test 31: Owner donor can access authorization

    def test_authorization_owner_donor_access(self):

        redemption = self.create_redemption()

        self.client.force_login(self.donor_user)

        response = self.client.get(self.get_redemption_detail_url(redemption))

        self.assertEqual(response.status_code, 200)

        self.assertTemplateUsed(response, "core/redemption_authorization.html")

        self.assertContains(response, redemption.authorization_reference)

    # Test 32: Other donor cannot access authorization

    def test_authorization_other_donor_denied(self):

        redemption = self.create_redemption()

        other_user = User.objects.create_user(
            username="other-donor",
            email="other-donor@example.invalid",
            password="test-password",
            role="Donor",
            is_active=True,
        )

        other_donor = Donor.objects.create(
            user=other_user,
            blood_group="O+",
            address="Other Address",
            city="Lucknow",
            state="Uttar Pradesh",
        )

        BloodSavingsAccount.objects.create(donor=other_donor, account_number="TEST-002")

        self.client.force_login(other_user)

        response = self.client.get(self.get_redemption_detail_url(redemption))

        self.assertEqual(response.status_code, 404)

        self.assertNotContains(response, redemption.authorization_reference, status_code=404)

    # Test 33: Assigned blood bank can access authorization

    def test_authorization_assigned_bank_access(self):

        redemption = self.create_redemption()

        self.client.force_login(self.bank_user)

        response = self.client.get(self.get_redemption_detail_url(redemption))

        self.assertEqual(response.status_code, 200)

        self.assertTemplateUsed(response, "core/redemption_authorization.html")

        self.assertContains(response, redemption.authorization_reference)

    # Test 34: Other blood bank cannot access authorization

    def test_authorization_other_bank_denied(self):

        redemption = self.create_redemption()

        other_bank_user = User.objects.create_user(
            username="other-bank",
            email="other-bank@example.invalid",
            password="test-password",
            role="Blood_Bank",
            is_active=True,
        )

        BloodBank.objects.create(
            user=other_bank_user,
            bank_name="Other Blood Bank",
            license_number="DEMO-002",
            contact_person="Other Manager",
            address="Other Address",
            city="Lucknow",
            state="Uttar Pradesh",
            verification_status="Approved",
        )

        self.client.force_login(other_bank_user)

        response = self.client.get(self.get_redemption_detail_url(redemption))

        self.assertEqual(response.status_code, 404)

        self.assertNotContains(response, redemption.authorization_reference, status_code=404)

    # Test 35: Admin can access authorization

    def test_authorization_admin_access(self):

        redemption = self.create_redemption()

        admin_user = User.objects.create_user(
            username="test-admin",
            email="admin@example.invalid",
            password="test-password",
            role="Admin",
            is_active=True,
        )

        self.client.force_login(admin_user)

        response = self.client.get(self.get_redemption_detail_url(redemption))

        self.assertEqual(response.status_code, 200)

        self.assertTemplateUsed(response, "core/redemption_authorization.html")

        self.assertContains(response, redemption.authorization_reference)

    # Test 36: Volunteer cannot access authorization

    def test_authorization_volunteer_denied(self):

        redemption = self.create_redemption()

        volunteer_user = User.objects.create_user(
            username="test-volunteer",
            email="volunteer@example.invalid",
            password="test-password",
            role="Volunteer",
            is_active=True,
        )

        Volunteer.objects.create(
            user=volunteer_user, address="Demo Address", city="Lucknow", state="Uttar Pradesh"
        )

        self.client.force_login(volunteer_user)

        response = self.client.get(self.get_redemption_detail_url(redemption))

        self.assertEqual(response.status_code, 403)

        self.assertNotContains(response, redemption.authorization_reference, status_code=403)

    # Test 37: Unauthenticated user cannot access authorization

    def test_authorization_unauthenticated_denied(self):

        redemption = self.create_redemption()

        url = self.get_redemption_detail_url(redemption)

        response = self.client.get(url)

        self.assertEqual(response.status_code, 302)

        self.assertRedirects(
            response, f"{reverse('login')}?next={url}", fetch_redirect_response=False
        )

    # Test 38: Issued authorization card displays correct data

    def test_issued_authorization_card(self):

        redemption = self.create_redemption()

        redeem(
            r=redemption,
            actor=self.bank_user,
            action="Issued",
            checks="Demo medical eligibility checks completed.",
            physical_issuance_confirmed=True,
        )

        redemption.refresh_from_db()

        self.client.force_login(self.donor_user)

        response = self.client.get(self.get_redemption_detail_url(redemption))

        self.assertEqual(response.status_code, 200)

        self.assertTemplateUsed(response, "core/redemption_authorization.html")

        authorization = response.context["redemption_authorization"]

        self.assertEqual(authorization["reference"], redemption.authorization_reference)

        self.assertEqual(authorization["status"], "Issued")

        self.assertTrue(authorization["physical_issuance_confirmed"])

        self.assertIsNotNone(authorization["issued_date"])

        self.assertContains(response, redemption.authorization_reference)

        self.assertContains(response, "Issued")

        # ==========================================

    # EMERGENCY BLOOD REQUEST TESTING
    # ==========================================

    def create_test_emergency(self, units=1):

        change(self.b, "O+", "RBC", 5, "Adjustment")

        request = EmergencyBloodRequest(
            patient_name="Demo Patient",
            hospital_name="Demo Hospital",
            blood_group="O+",
            blood_component="RBC",
            required_units=units,
            location="Demo Hospital Address",
            city="Lucknow",
            urgency_level="Critical",
            required_datetime=(timezone.now() + timedelta(hours=2)),
        )

        return create_emergency_request(r=request, actor=self.donor_user)

    def accept_test_emergency(self, request):

        return emergency(r=request, actor=self.bank_user, action="Accepted")

    # Test 39: Emergency request creation

    def test_local_decline_keeps_other_bank_eligible(self):
        from .views import scoped

        other = User.objects.create_user(
            username="second", email="other@example.invalid", role="Blood_Bank"
        )
        BloodBank.objects.create(
            user=other,
            bank_name="Other",
            license_number="OTHER",
            city=self.b.city,
            verification_status="Approved",
        )
        req = self.create_test_emergency()
        emergency(req, self.bank_user, "Decline")
        self.assertFalse(scoped(self.bank_user, "emergencies").filter(pk=req.pk).exists())
        self.assertTrue(scoped(other, "emergencies").filter(pk=req.pk).exists())
        with self.assertRaises(ValidationError):
            self.accept_test_emergency(req)
        emergency(req, other, "Decline")
        req.refresh_from_db()
        self.assertEqual(req.status, "Rejected")

    def test_callback_visible_only_after_acceptance(self):
        req = self.create_test_emergency()
        req.callback_number = "9876543210"
        req.save(update_fields=["callback_number"])
        url = f"/records/emergencies/{req.pk}/"
        self.client.force_login(self.bank_user)
        self.assertNotContains(self.client.get(url), req.callback_number)
        self.accept_test_emergency(req)
        self.assertContains(self.client.get(url), req.callback_number)

    def test_inventory_forms(self):
        for user, key in [(self.donor_user, "redemptions"), (self.bank_user, "exchanges")]:
            self.client.force_login(user)
            response = self.client.get(f"/records/{key}/new/")
            self.assertContains(response, "stock-choices")
            self.assertEqual(self.client.get("/records/stock/").status_code, 200)

    def test_emergency_creation(self):

        request = self.create_test_emergency()

        self.assertEqual(request.status, "Pending")

        self.assertEqual(request.requester_id, self.donor_user.pk)

        self.assertIsNone(request.assigned_blood_bank_id)

        self.assertTrue(
            Notification.objects.filter(
                user=self.bank_user, title="New emergency blood request"
            ).exists()
        )

    # Test 40: Successful acceptance

    def test_emergency_acceptance(self):

        request = self.create_test_emergency()

        self.accept_test_emergency(request)

        request.refresh_from_db()

        self.assertEqual(request.status, "Accepted")

        self.assertEqual(request.assigned_blood_bank_id, self.b.pk)

        self.assertEqual(request.accepted_by_id, self.bank_user.pk)

        self.assertIsNotNone(request.accepted_date)

        stock_record = BloodStock.objects.get(
            blood_bank=self.b, blood_group="O+", blood_component="RBC"
        )

        self.assertEqual(stock_record.available_units, 5)

    # Test 41: Insufficient stock during acceptance

    def test_emergency_insufficient_stock(self):

        request = self.create_test_emergency(units=6)

        with self.assertRaises(ValidationError):
            self.accept_test_emergency(request)

        request.refresh_from_db()

        self.assertEqual(request.status, "Pending")

        self.assertIsNone(request.assigned_blood_bank_id)

    # Test 42: Successful physical fulfilment

    def test_emergency_successful_fulfilment(self):

        request = self.create_test_emergency(units=2)

        self.accept_test_emergency(request)

        emergency(
            r=request,
            actor=self.bank_user,
            action="Fulfilled",
            physical_fulfilment_confirmed=True,
            fulfilment_remarks=("Required blood units physically issued."),
        )

        request.refresh_from_db()

        stock_record = BloodStock.objects.get(
            blood_bank=self.b, blood_group="O+", blood_component="RBC"
        )

        self.assertEqual(request.status, "Fulfilled")

        self.assertEqual(stock_record.available_units, 3)

        self.assertTrue(request.physical_fulfilment_confirmed)

        self.assertEqual(request.fulfilled_by_id, self.bank_user.pk)

        self.assertIsNotNone(request.fulfilled_date)

        self.assertTrue(
            BloodStockTransaction.objects.filter(
                blood_stock=stock_record,
                transaction_type="Issue",
                reference_id=request.pk,
                units=-2,
            ).exists()
        )

    # Test 43: Physical confirmation is mandatory

    def test_emergency_missing_confirmation(self):

        request = self.create_test_emergency()

        self.accept_test_emergency(request)

        with self.assertRaises(ValidationError):
            emergency(
                r=request,
                actor=self.bank_user,
                action="Fulfilled",
                fulfilment_remarks=("Required blood units physically issued."),
            )

        request.refresh_from_db()

        self.assertEqual(request.status, "Accepted")

        self.assertFalse(request.physical_fulfilment_confirmed)

        self.assertIsNone(request.fulfilled_date)

        stock_record = BloodStock.objects.get(
            blood_bank=self.b, blood_group="O+", blood_component="RBC"
        )

        self.assertEqual(stock_record.available_units, 5)

    # Test 44: Duplicate fulfilment prevention

    def test_emergency_duplicate_fulfilment(self):

        request = self.create_test_emergency()

        self.accept_test_emergency(request)

        for attempt in range(2):
            if attempt == 0:
                emergency(
                    r=request,
                    actor=self.bank_user,
                    action="Fulfilled",
                    physical_fulfilment_confirmed=True,
                    fulfilment_remarks=("Physical issuance completed successfully."),
                )

            else:
                with self.assertRaises(ValidationError):
                    emergency(
                        r=request,
                        actor=self.bank_user,
                        action="Fulfilled",
                        physical_fulfilment_confirmed=True,
                        fulfilment_remarks=("Physical issuance completed successfully."),
                    )

        stock_record = BloodStock.objects.get(
            blood_bank=self.b, blood_group="O+", blood_component="RBC"
        )

        self.assertEqual(stock_record.available_units, 4)

        self.assertEqual(
            BloodStockTransaction.objects.filter(
                blood_stock=stock_record, transaction_type="Issue", reference_id=request.pk
            ).count(),
            1,
        )

    # Test 45: Donor cancellation

    def test_emergency_cancellation(self):

        request = self.create_test_emergency()

        self.accept_test_emergency(request)

        emergency(r=request, actor=self.donor_user, action="Cancelled")

        request.refresh_from_db()

        self.assertEqual(request.status, "Cancelled")

        self.assertEqual(request.processed_by_id, self.donor_user.pk)

        stock_record = BloodStock.objects.get(
            blood_bank=self.b, blood_group="O+", blood_component="RBC"
        )

        self.assertEqual(stock_record.available_units, 5)

    # Test 46: Bank rejection

    def test_emergency_rejection(self):

        request = self.create_test_emergency()

        self.accept_test_emergency(request)

        reason = "Required blood units are unavailable."

        emergency(r=request, actor=self.bank_user, action="Rejected", rejection_reason=reason)

        request.refresh_from_db()

        self.assertEqual(request.status, "Rejected")

        self.assertEqual(request.rejection_reason, reason)

        self.assertEqual(request.processed_by_id, self.bank_user.pk)

        self.assertFalse(request.physical_fulfilment_confirmed)

    # Test 47: Automatic expiry

    def test_emergency_expiry(self):

        request = self.create_test_emergency()

        self.accept_test_emergency(request)

        EmergencyBloodRequest.objects.filter(pk=request.pk).update(
            required_datetime=(timezone.now() - timedelta(minutes=1))
        )

        expired_count = expire_emergency_requests()

        request.refresh_from_db()

        self.assertEqual(expired_count, 1)

        self.assertEqual(request.status, "Expired")

        self.assertIsNotNone(request.processed_date)

        self.assertIsNone(request.processed_by_id)

        self.assertEqual(expire_emergency_requests(), 0)

    # Test 48: Unauthorized cancellation

    def test_emergency_unauthorized_cancellation(self):

        request = self.create_test_emergency()

        other_user = User.objects.create_user(
            username="other-emergency-donor",
            email="other-emergency@example.invalid",
            password="test-password",
            role="Donor",
            is_active=True,
        )

        with self.assertRaises(ValidationError):
            emergency(r=request, actor=other_user, action="Cancelled")

        request.refresh_from_db()

        self.assertEqual(request.status, "Pending")

    # Test 49: Invalid action prevention

    def test_emergency_invalid_action(self):

        request = self.create_test_emergency()

        with self.assertRaises(ValidationError):
            emergency(r=request, actor=self.bank_user, action="InvalidStatus")

        request.refresh_from_db()

        self.assertEqual(request.status, "Pending")

    # Test 50: Stock revalidation during fulfilment

    def test_emergency_stock_revalidation(self):

        request = self.create_test_emergency(units=3)

        self.accept_test_emergency(request)

        change(self.b, "O+", "RBC", -4, "Adjustment")

        with self.assertRaises(ValidationError):
            emergency(
                r=request,
                actor=self.bank_user,
                action="Fulfilled",
                physical_fulfilment_confirmed=True,
                fulfilment_remarks=("Physical issuance confirmation for testing."),
            )

        request.refresh_from_db()

        stock_record = BloodStock.objects.get(
            blood_bank=self.b, blood_group="O+", blood_component="RBC"
        )

        self.assertEqual(request.status, "Accepted")

        self.assertEqual(stock_record.available_units, 1)

        self.assertFalse(request.physical_fulfilment_confirmed)

    # Test 51: Atomic rollback

    def test_emergency_atomic_rollback(self):

        request = self.create_test_emergency()

        self.accept_test_emergency(request)

        stock_record = BloodStock.objects.get(
            blood_bank=self.b, blood_group="O+", blood_component="RBC"
        )

        original_transactions = BloodStockTransaction.objects.filter(
            blood_stock=stock_record
        ).count()

        with patch(
            "core.services.notify",
            side_effect=IntegrityError("Simulated notification database failure"),
        ):
            with self.assertRaises(IntegrityError):
                emergency(
                    r=request,
                    actor=self.bank_user,
                    action="Fulfilled",
                    physical_fulfilment_confirmed=True,
                    fulfilment_remarks=("Physical issuance confirmation for testing."),
                )

        request.refresh_from_db()

        stock_record.refresh_from_db()

        self.assertEqual(request.status, "Accepted")

        self.assertEqual(stock_record.available_units, 5)

        self.assertFalse(request.physical_fulfilment_confirmed)

        self.assertIsNone(request.fulfilled_date)

        self.assertEqual(
            BloodStockTransaction.objects.filter(blood_stock=stock_record).count(),
            original_transactions,
        )

        # ==========================================

    # BLOOD EXCHANGE TESTING
    # ==========================================

    def create_test_exchange(self):

        self.receiver_user = User.objects.create_user(
            username="exchange-receiver",
            email="exchange-receiver@example.invalid",
            password="test-password",
            role="Blood_Bank",
            is_active=True,
        )

        self.receiver_bank = BloodBank.objects.create(
            user=self.receiver_user,
            bank_name="Receiver Blood Bank",
            license_number="EXCHANGE-002",
            contact_person="Receiver Manager",
            address="Demo Address",
            city="Lucknow",
            state="Uttar Pradesh",
            verification_status="Approved",
        )

        # Requesting bank stock

        change(self.b, "A+", "RBC", 10, "Adjustment")
        change(self.b, "O-", "RBC", 2, "Adjustment")

        # Receiving bank stock

        change(self.receiver_bank, "A+", "RBC", 5, "Adjustment")

        change(self.receiver_bank, "O-", "RBC", 8, "Adjustment")

        request = BloodExchangeRequest(
            receiving_bank=self.receiver_bank,
            required_blood_group="O-",
            required_component="RBC",
            required_units=2,
            offered_blood_group="A+",
            offered_component="RBC",
            offered_units=3,
        )

        return create_exchange_request(r=request, actor=self.bank_user)

    def move_exchange_to_transit(self, request):

        exchange(r=request, actor=self.receiver_user, action="Approved")

        return exchange(r=request, actor=self.bank_user, action="In_Transit")

    def exchange_stock_snapshot(self):

        return {
            (self.b.pk, "A+"): BloodStock.objects.get(
                blood_bank=self.b, blood_group="A+", blood_component="RBC"
            ).available_units,
            (self.b.pk, "O-"): BloodStock.objects.get(
                blood_bank=self.b, blood_group="O-", blood_component="RBC"
            ).available_units,
            (self.receiver_bank.pk, "A+"): BloodStock.objects.get(
                blood_bank=self.receiver_bank, blood_group="A+", blood_component="RBC"
            ).available_units,
            (self.receiver_bank.pk, "O-"): BloodStock.objects.get(
                blood_bank=self.receiver_bank, blood_group="O-", blood_component="RBC"
            ).available_units,
        }

    # Test 52: Exchange creation

    def test_exchange_creation(self):

        request = self.create_test_exchange()

        self.assertEqual(request.status, "Pending")

        self.assertEqual(request.requesting_bank_id, self.b.pk)

        self.assertFalse(request.requester_confirmed)
        self.assertFalse(request.receiver_confirmed)

    # Test 53: Self-exchange prevention

    def test_exchange_self_exchange(self):

        request = BloodExchangeRequest(
            receiving_bank=self.b,
            required_blood_group="O-",
            required_component="RBC",
            required_units=2,
            offered_blood_group="A+",
            offered_component="RBC",
            offered_units=3,
        )

        with self.assertRaises(ValidationError):
            create_exchange_request(r=request, actor=self.bank_user)

    # Test 54: Unauthorized approval

    def test_exchange_unauthorized_approval(self):

        request = self.create_test_exchange()

        with self.assertRaises(ValidationError):
            exchange(r=request, actor=self.bank_user, action="Approved")

        request.refresh_from_db()

        self.assertEqual(request.status, "Pending")

    # Test 55: Successful approval

    def test_exchange_approval(self):

        request = self.create_test_exchange()

        before = self.exchange_stock_snapshot()

        exchange(r=request, actor=self.receiver_user, action="Approved")

        request.refresh_from_db()

        self.assertEqual(request.status, "Approved")

        self.assertEqual(request.approved_by_id, self.receiver_user.pk)

        self.assertIsNotNone(request.approved_date)

        self.assertEqual(self.exchange_stock_snapshot(), before)

    # Test 56: First confirmation does not transfer stock

    def test_exchange_first_confirmation(self):

        request = self.create_test_exchange()

        self.move_exchange_to_transit(request)

        before = self.exchange_stock_snapshot()

        exchange(
            r=request, actor=self.bank_user, action="Confirm", physical_exchange_confirmed=True
        )

        request.refresh_from_db()

        self.assertTrue(request.requester_confirmed)

        self.assertFalse(request.receiver_confirmed)

        self.assertEqual(request.status, "In_Transit")

        self.assertEqual(self.exchange_stock_snapshot(), before)

    # Test 57: Successful exchange completion

    def test_exchange_successful_completion(self):

        request = self.create_test_exchange()

        self.move_exchange_to_transit(request)

        exchange(
            r=request, actor=self.bank_user, action="Confirm", physical_exchange_confirmed=True
        )

        exchange(
            r=request, actor=self.receiver_user, action="Confirm", physical_exchange_confirmed=True
        )

        request.refresh_from_db()

        self.assertEqual(request.status, "Completed")

        self.assertTrue(request.requester_confirmed)
        self.assertTrue(request.receiver_confirmed)

        self.assertIsNotNone(request.completed_date)

        self.assertEqual(
            self.exchange_stock_snapshot(),
            {
                (self.b.pk, "A+"): 7,
                (self.b.pk, "O-"): 4,
                (self.receiver_bank.pk, "A+"): 8,
                (self.receiver_bank.pk, "O-"): 6,
            },
        )

        self.assertEqual(
            BloodStockTransaction.objects.filter(
                reference_id=request.pk, transaction_type__in=["Exchange_In", "Exchange_Out"]
            ).count(),
            4,
        )

    # Test 58: Missing physical confirmation

    def test_exchange_missing_confirmation(self):

        request = self.create_test_exchange()

        self.move_exchange_to_transit(request)

        with self.assertRaises(ValidationError):
            exchange(r=request, actor=self.bank_user, action="Confirm")

        request.refresh_from_db()

        self.assertFalse(request.requester_confirmed)

    # Test 59: Duplicate confirmation prevention

    def test_exchange_duplicate_confirmation(self):

        request = self.create_test_exchange()

        self.move_exchange_to_transit(request)

        exchange(
            r=request, actor=self.bank_user, action="Confirm", physical_exchange_confirmed=True
        )

        with self.assertRaises(ValidationError):
            exchange(
                r=request, actor=self.bank_user, action="Confirm", physical_exchange_confirmed=True
            )

        request.refresh_from_db()

        self.assertEqual(request.status, "In_Transit")

        self.assertFalse(request.receiver_confirmed)

    # Test 60: Exchange rejection

    def test_exchange_rejection(self):

        request = self.create_test_exchange()

        before = self.exchange_stock_snapshot()

        exchange(
            r=request,
            actor=self.receiver_user,
            action="Rejected",
            rejection_reason="Unable to arrange exchange.",
        )

        request.refresh_from_db()

        self.assertEqual(request.status, "Rejected")

        self.assertEqual(request.rejection_reason, "Unable to arrange exchange.")

        self.assertEqual(self.exchange_stock_snapshot(), before)

    # Test 61: Exchange cancellation

    def test_exchange_cancellation(self):

        request = self.create_test_exchange()

        before = self.exchange_stock_snapshot()

        exchange(
            r=request,
            actor=self.bank_user,
            action="Cancelled",
            cancellation_reason="Exchange no longer required.",
        )

        request.refresh_from_db()

        self.assertEqual(request.status, "Cancelled")

        self.assertEqual(self.exchange_stock_snapshot(), before)

    # Test 62: Stock revalidation

    def test_exchange_stock_revalidation(self):

        request = self.create_test_exchange()

        self.move_exchange_to_transit(request)

        exchange(
            r=request, actor=self.bank_user, action="Confirm", physical_exchange_confirmed=True
        )

        change(self.b, "A+", "RBC", -9, "Adjustment")

        before = self.exchange_stock_snapshot()

        with self.assertRaises(ValidationError):
            exchange(
                r=request,
                actor=self.receiver_user,
                action="Confirm",
                physical_exchange_confirmed=True,
            )

        request.refresh_from_db()

        self.assertEqual(request.status, "In_Transit")

        self.assertTrue(request.requester_confirmed)

        self.assertFalse(request.receiver_confirmed)

        self.assertEqual(self.exchange_stock_snapshot(), before)

    # Test 63: Atomic rollback during stock transfer

    def test_exchange_atomic_rollback(self):

        request = self.create_test_exchange()

        self.move_exchange_to_transit(request)

        exchange(
            r=request, actor=self.bank_user, action="Confirm", physical_exchange_confirmed=True
        )

        before = self.exchange_stock_snapshot()

        original_change = change

        def fail_during_transfer(*args, **kwargs):

            if args[4] == "Exchange_In":
                raise IntegrityError("Simulated stock transfer failure")

            return original_change(*args, **kwargs)

        with patch("core.services.change", side_effect=fail_during_transfer):
            with self.assertRaises(IntegrityError):
                exchange(
                    r=request,
                    actor=self.receiver_user,
                    action="Confirm",
                    physical_exchange_confirmed=True,
                )

        request.refresh_from_db()

        self.assertEqual(request.status, "In_Transit")

        self.assertTrue(request.requester_confirmed)

        self.assertFalse(request.receiver_confirmed)

        self.assertEqual(self.exchange_stock_snapshot(), before)

        self.assertFalse(
            BloodStockTransaction.objects.filter(
                reference_id=request.pk, transaction_type__in=["Exchange_In", "Exchange_Out"]
            ).exists()
        )

    def create_test_camp(self):

        self.camp_admin = User.objects.create_user(
            username="camp-admin",
            email="camp-admin@example.invalid",
            password="test-password",
            role="Admin",
            is_active=True,
        )

        self.camp_volunteer_user = User.objects.create_user(
            username="camp-volunteer",
            email="camp-volunteer@example.invalid",
            password="test-password",
            role="Volunteer",
            is_active=True,
        )

        self.camp_volunteer = Volunteer.objects.create(
            user=self.camp_volunteer_user,
            address="Demo Address",
            city="Lucknow",
            state="Uttar Pradesh",
        )

        return DonationCamp.objects.create(
            camp_name="Test Donation Camp",
            description="Blood donation camp for testing",
            address="Demo Camp Address",
            city="Lucknow",
            state="Uttar Pradesh",
            camp_date=(timezone.localdate() + timedelta(days=2)),
            start_time=time(9, 0),
            end_time=time(17, 0),
            created_by=self.camp_admin,
            collaboration_enabled=True,
            status="Upcoming",
        )

    def create_test_collaboration(self):

        camp = self.create_test_camp()

        return request_camp_participation(camp=camp, actor=self.bank_user, action="Collaborate")

    def create_test_participation(self):

        camp = self.create_test_camp()

        return request_camp_participation(
            camp=camp, actor=self.camp_volunteer_user, action="Participate"
        )

    def move_test_camp_to_past(self, camp):

        camp.camp_date = timezone.localdate() - timedelta(days=1)

        camp.save(update_fields=["camp_date"])

        return camp

    def test_camp_collaboration_creation(self):

        record = self.create_test_collaboration()

        self.assertEqual(record.status, "Pending")

        self.assertEqual(record.blood_bank_id, self.b.pk)

        self.assertIsNone(record.approval_date)

    def test_duplicate_camp_collaboration(self):

        record = self.create_test_collaboration()

        with self.assertRaises(ValidationError):
            request_camp_participation(camp=record.camp, actor=self.bank_user, action="Collaborate")

        self.assertEqual(
            CampCollaboration.objects.filter(camp=record.camp, blood_bank=self.b).count(), 1
        )

    def test_disabled_camp_collaboration(self):

        camp = self.create_test_camp()

        camp.collaboration_enabled = False

        camp.save(update_fields=["collaboration_enabled"])

        with self.assertRaises(ValidationError):
            request_camp_participation(camp=camp, actor=self.bank_user, action="Collaborate")

    def test_unapproved_bank_cannot_collaborate(self):

        camp = self.create_test_camp()

        self.b.verification_status = "Pending"

        self.b.save(update_fields=["verification_status"])

        with self.assertRaises(ValidationError):
            request_camp_participation(camp=camp, actor=self.bank_user, action="Collaborate")

    def test_camp_collaboration_approval(self):

        record = self.create_test_collaboration()

        manage_camp_participation(record=record, actor=self.camp_admin, action="Approve")

        record.refresh_from_db()

        self.assertEqual(record.status, "Approved")

        self.assertEqual(record.approved_by_id, self.camp_admin.pk)

        self.assertIsNotNone(record.approval_date)

        self.assertIsNotNone(record.processed_date)

    def test_unauthorized_collaboration_approval(self):

        record = self.create_test_collaboration()

        with self.assertRaises(ValidationError):
            manage_camp_participation(record=record, actor=self.bank_user, action="Approve")

        record.refresh_from_db()

        self.assertEqual(record.status, "Pending")

    def test_camp_collaboration_rejection(self):

        record = self.create_test_collaboration()

        manage_camp_participation(
            record=record,
            actor=self.camp_admin,
            action="Reject",
            rejection_reason="Required facilities unavailable.",
        )

        record.refresh_from_db()

        self.assertEqual(record.status, "Rejected")

        self.assertEqual(record.rejection_reason, "Required facilities unavailable.")

    def test_camp_collaboration_rejection_without_reason(self):

        record = self.create_test_collaboration()

        with self.assertRaises(ValidationError):
            manage_camp_participation(record=record, actor=self.camp_admin, action="Reject")

        record.refresh_from_db()

        self.assertEqual(record.status, "Pending")

    def test_camp_collaboration_cancellation(self):

        record = self.create_test_collaboration()

        manage_camp_participation(record=record, actor=self.bank_user, action="Cancel")

        record.refresh_from_db()

        self.assertEqual(record.status, "Cancelled")

        self.assertEqual(record.processed_by_id, self.bank_user.pk)

    def test_volunteer_participation_creation(self):

        record = self.create_test_participation()

        self.assertEqual(record.status, "Pending")

        self.assertEqual(record.volunteer_id, self.camp_volunteer.pk)

    def test_duplicate_volunteer_participation(self):

        record = self.create_test_participation()

        with self.assertRaises(ValidationError):
            request_camp_participation(
                camp=record.camp, actor=self.camp_volunteer_user, action="Participate"
            )

        self.assertEqual(
            VolunteerParticipation.objects.filter(
                camp=record.camp, volunteer=self.camp_volunteer
            ).count(),
            1,
        )

    def test_volunteer_participation_approval(self):

        record = self.create_test_participation()

        manage_camp_participation(record=record, actor=self.camp_admin, action="Approve")

        record.refresh_from_db()

        self.assertEqual(record.status, "Approved")

        self.assertEqual(record.approved_by_id, self.camp_admin.pk)

        self.assertIsNotNone(record.approval_date)

    def test_volunteer_cannot_mark_own_attendance(self):

        record = self.create_test_participation()

        manage_camp_participation(record=record, actor=self.camp_admin, action="Approve")

        self.move_test_camp_to_past(record.camp)

        with self.assertRaises(ValidationError):
            manage_camp_participation(
                record=record, actor=self.camp_volunteer_user, action="Participated"
            )

        record.refresh_from_db()

        self.assertEqual(record.status, "Approved")

    def test_attendance_before_camp_start(self):

        record = self.create_test_participation()

        manage_camp_participation(record=record, actor=self.camp_admin, action="Approve")

        with self.assertRaises(ValidationError):
            manage_camp_participation(record=record, actor=self.camp_admin, action="Participated")

        record.refresh_from_db()

        self.assertEqual(record.status, "Approved")

    def test_volunteer_successful_attendance(self):

        record = self.create_test_participation()

        manage_camp_participation(record=record, actor=self.camp_admin, action="Approve")

        self.move_test_camp_to_past(record.camp)

        manage_camp_participation(record=record, actor=self.camp_admin, action="Participated")

        record.refresh_from_db()

        self.assertEqual(record.status, "Participated")

        self.assertIsNotNone(record.participated_date)

    def test_volunteer_participation_cancellation(self):

        record = self.create_test_participation()

        manage_camp_participation(record=record, actor=self.camp_volunteer_user, action="Cancel")

        record.refresh_from_db()

        self.assertEqual(record.status, "Cancelled")

    def test_camp_cancellation_updates_all_requests(self):

        camp = self.create_test_camp()

        collaboration = request_camp_participation(
            camp=camp, actor=self.bank_user, action="Collaborate"
        )

        participation = request_camp_participation(
            camp=camp, actor=self.camp_volunteer_user, action="Participate"
        )

        manage_camp_participation(record=collaboration, actor=self.camp_admin, action="Approve")

        update_camp_status(camp=camp, action="Cancel", actor=self.camp_admin)

        camp.refresh_from_db()

        collaboration.refresh_from_db()

        participation.refresh_from_db()

        self.assertEqual(camp.status, "Cancelled")

        self.assertEqual(collaboration.status, "Cancelled")

        self.assertEqual(participation.status, "Cancelled")

    def test_camp_cannot_complete_early(self):

        camp = self.create_test_camp()

        with self.assertRaises(ValidationError):
            update_camp_status(camp=camp, action="Complete", actor=self.camp_admin)

        camp.refresh_from_db()

        self.assertEqual(camp.status, "Upcoming")

    def test_camp_successful_completion(self):

        record = self.create_test_collaboration()

        camp = record.camp

        self.move_test_camp_to_past(camp)

        update_camp_status(camp=camp, action="Complete", actor=self.camp_admin)

        camp.refresh_from_db()

        record.refresh_from_db()

        self.assertEqual(camp.status, "Completed")

        self.assertEqual(record.status, "Cancelled")

    def test_unauthorized_camp_cancellation(self):

        camp = self.create_test_camp()

        with self.assertRaises(ValidationError):
            update_camp_status(camp=camp, action="Cancel", actor=self.bank_user)

        camp.refresh_from_db()

        self.assertEqual(camp.status, "Upcoming")

    def build_test_camp_donation(self, camp):

        return Donation(
            donor=self.d,
            blood_bank=self.b,
            camp=camp,
            donation_reference="CAMP-DON-TEST-001",
            donation_date=camp.camp_date,
            blood_group="O+",
            donated_units=1,
        )

    def test_camp_donation_with_approved_collaboration(self):

        record = self.create_test_collaboration()

        manage_camp_participation(record=record, actor=self.camp_admin, action="Approve")

        camp = self.move_test_camp_to_past(record.camp)

        donation = self.build_test_camp_donation(camp)

        donation = create_donation(donation=donation, actor=self.bank_user)

        self.assertEqual(donation.verification_status, "Pending")

        self.assertEqual(donation.camp_id, camp.pk)

        verify(donation, self.bank_user, True)

        donation.refresh_from_db()

        self.a.refresh_from_db()

        self.assertEqual(donation.verification_status, "Verified")

        self.assertEqual(self.a.total_credits, 1)

    def test_camp_donation_without_approval(self):

        record = self.create_test_collaboration()

        camp = self.move_test_camp_to_past(record.camp)

        donation = self.build_test_camp_donation(camp)

        with self.assertRaises(ValidationError):
            create_donation(donation=donation, actor=self.bank_user)

        self.assertFalse(Donation.objects.filter(camp=camp).exists())

    def test_camp_donation_with_participated_collaboration(self):

        record = self.create_test_collaboration()

        manage_camp_participation(record=record, actor=self.camp_admin, action="Approve")

        camp = self.move_test_camp_to_past(record.camp)

        manage_camp_participation(record=record, actor=self.camp_admin, action="Participated")

        donation = create_donation(
            donation=self.build_test_camp_donation(camp), actor=self.bank_user
        )

        self.assertEqual(donation.verification_status, "Pending")

    def test_cancelled_camp_donation_not_allowed(self):

        record = self.create_test_collaboration()

        manage_camp_participation(record=record, actor=self.camp_admin, action="Approve")

        update_camp_status(camp=record.camp, action="Cancel", actor=self.camp_admin)

        camp = self.move_test_camp_to_past(record.camp)

        with self.assertRaises(ValidationError):
            create_donation(donation=self.build_test_camp_donation(camp), actor=self.bank_user)


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", BLOOD_CREDITS_PER_DONATION=1
)
class AdminAnalyticsTests(TestCase):
    def setUp(self):

        self.admin = User.objects.create_user(
            username="analytics-admin",
            email="analytics-admin@example.invalid",
            password="test-password",
            role="Admin",
            is_active=True,
        )

        self.bank_user = User.objects.create_user(
            username="analytics-bank",
            email="analytics-bank@example.invalid",
            password="test-password",
            role="Blood_Bank",
            is_active=True,
        )

        self.blood_bank = BloodBank.objects.create(
            user=self.bank_user,
            bank_name="Analytics Blood Bank",
            license_number="ANALYTICS-001",
            contact_person="Bank Manager",
            address="Demo Address",
            city="Lucknow",
            state="Uttar Pradesh",
            verification_status="Approved",
        )

        self.donor_user = User.objects.create_user(
            username="analytics-donor",
            email="analytics-donor@example.invalid",
            password="test-password",
            role="Donor",
            is_active=True,
        )

        self.donor = Donor.objects.create(
            user=self.donor_user,
            blood_group="O+",
            address="Demo Address",
            city="Lucknow",
            state="Uttar Pradesh",
        )

        self.account = BloodSavingsAccount.objects.create(
            donor=self.donor, account_number="ANALYTICS-ACCOUNT-001"
        )

        self.volunteer_user = User.objects.create_user(
            username="analytics-volunteer",
            email="analytics-volunteer@example.invalid",
            password="test-password",
            role="Volunteer",
            is_active=True,
        )

        self.volunteer = Volunteer.objects.create(
            user=self.volunteer_user, address="Demo Address", city="Lucknow", state="Uttar Pradesh"
        )

    # 1. Admin can access analytics

    def test_admin_can_access_analytics(self):

        data = get_admin_analytics(self.admin)

        self.assertEqual(data["donors"]["total"], 1)

        self.assertEqual(data["volunteers"]["total"], 1)

        self.assertEqual(data["active_approved_banks"], 1)

        self.assertEqual(data["users"]["total_users"], 4)

    # 2. Donor cannot access analytics

    def test_donor_cannot_access_analytics(self):

        with self.assertRaises(PermissionDenied):
            get_admin_analytics(self.donor_user)

    # 3. Blood Bank cannot access analytics

    def test_bank_cannot_access_analytics(self):

        with self.assertRaises(PermissionDenied):
            get_admin_analytics(self.bank_user)

    # 4. Volunteer cannot access analytics

    def test_volunteer_cannot_access_analytics(self):

        with self.assertRaises(PermissionDenied):
            get_admin_analytics(self.volunteer_user)

    # 5. Correct inventory aggregation

    def test_inventory_aggregation(self):

        change(self.blood_bank, "O+", "RBC", 10, "Adjustment")

        change(self.blood_bank, "O+", "Plasma", 5, "Adjustment")

        data = get_admin_analytics(self.admin)

        row = next(item for item in data["inventory_table"] if item["blood_group"] == "O+")

        self.assertEqual(row["rbc"], 10)

        self.assertEqual(row["plasma"], 5)

        self.assertEqual(row["total"], 15)

        self.assertEqual(data["total_stock_units"], 15)

    # 6. Inactive bank inventory excluded

    def test_inactive_bank_inventory_excluded(self):

        change(self.blood_bank, "O+", "RBC", 10, "Adjustment")

        self.bank_user.is_active = False

        self.bank_user.save(update_fields=["is_active"])

        data = get_admin_analytics(self.admin)

        self.assertEqual(data["total_stock_units"], 0)

        self.assertEqual(data["active_approved_banks"], 0)

        # Physical stock record still exists

        self.assertEqual(
            BloodStock.objects.get(
                blood_bank=self.blood_bank, blood_group="O+", blood_component="RBC"
            ).available_units,
            10,
        )

    # 7. Missing inventory groups show zero

    def test_missing_inventory_groups_show_zero(self):

        data = get_admin_analytics(self.admin)

        self.assertEqual(len(data["inventory_table"]), 8)

        for row in data["inventory_table"]:
            self.assertEqual(row["total"], 0)

            self.assertEqual(row["rbc"], 0)

            self.assertEqual(row["plasma"], 0)

            self.assertEqual(row["platelets"], 0)

            self.assertEqual(row["whole_blood"], 0)

    # 8. Donation statistics

    def test_donation_statistics(self):

        donation = Donation.objects.create(
            donor=self.donor,
            blood_bank=self.blood_bank,
            donation_reference="ANALYTICS-DON-001",
            donation_date=timezone.localdate(),
            blood_group="O+",
            donated_units=1,
        )

        verify(donation, self.bank_user, True)

        Donation.objects.create(
            donor=self.donor,
            blood_bank=self.blood_bank,
            donation_reference="ANALYTICS-DON-002",
            donation_date=timezone.localdate(),
            blood_group="O+",
            donated_units=1,
        )

        data = get_admin_analytics(self.admin)

        self.assertEqual(data["donations"]["Verified"], 1)

        self.assertEqual(data["donations"]["Pending"], 1)

        self.assertEqual(data["donation_summary"]["total_donated_units"], 1)

        self.assertEqual(data["donation_summary"]["awaiting_processing_count"], 1)

    # 9. Blood savings calculation

    def test_blood_savings_aggregation(self):

        self.account.total_credits = 10

        self.account.reserved_credits = 3

        self.account.redeemed_credits = 2

        self.account.save()

        data = get_admin_analytics(self.admin)

        savings = data["savings"]

        self.assertEqual(savings["total_credits"], 10)

        self.assertEqual(savings["reserved_credits"], 3)

        self.assertEqual(savings["redeemed_credits"], 2)

        self.assertEqual(savings["available_credits"], 5)

    # 10. Monthly donation trend

    def test_monthly_donation_trend(self):

        donation = Donation.objects.create(
            donor=self.donor,
            blood_bank=self.blood_bank,
            donation_reference="ANALYTICS-MONTH-001",
            donation_date=timezone.localdate(),
            blood_group="O+",
            donated_units=1,
        )

        verify(donation, self.bank_user, True)

        data = get_admin_analytics(self.admin)

        monthly = data["charts"]["monthly"]

        self.assertEqual(len(monthly["labels"]), 6)

        self.assertEqual(len(monthly["donations"]), 6)

        self.assertEqual(monthly["donations"][-1], 1)

        self.assertEqual(sum(monthly["donations"]), 1)

        self.assertEqual(sum(monthly["emergencies"]), 0)

    # 11. Admin dashboard integration

    def test_admin_dashboard_contains_analytics(self):

        self.client.force_login(self.admin)

        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)

        self.assertIn("analytics", response.context)

        self.assertContains(response, "Admin Analytics")

        self.assertContains(response, "admin-analytics-data")

        self.assertContains(response, "admin_analytics.css")

        self.assertContains(response, "inventoryChart")
        self.assertContains(response, "vendor/chartjs/dist/chart.umd.js")
        self.assertNotContains(response, "cdn.jsdelivr.net/npm/chart.js")
        self.assertContains(response, "<canvas", count=7)

    # 12. Non-admin dashboard data privacy

    def test_non_admin_dashboard_hides_analytics(self):

        users = [self.donor_user, self.bank_user, self.volunteer_user]

        for user in users:
            with self.subTest(role=user.role):
                self.client.force_login(user)

                response = self.client.get(reverse("dashboard"))

                self.assertEqual(response.status_code, 200)

                self.assertIsNone(response.context.get("analytics"))

                self.assertNotContains(response, "admin-analytics-data")

                self.assertNotContains(response, "admin_analytics.css")

                self.client.logout()
