from django.test import TestCase
from django.urls import reverse

from .models import BloodBank, BloodStock, Donor, User


class NearbyBankTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create(username="donor", email="donor@example.invalid")
        Donor.objects.create(user=cls.user, blood_group="O+", city="Lucknow", address="Test")
        cls.query = {"blood_group": "O+", "blood_component": "RBC", "required_units": 2}

    def setUp(self):
        self.client.force_login(self.user)

    def add_bank(self, name, latitude, units=2, city="Lucknow", status="Approved", active=True):
        user = User.objects.create(
            username=name, email=f"{name}@example.invalid", role="Blood_Bank", is_active=active
        )
        bank = BloodBank.objects.create(
            user=user,
            bank_name=name,
            license_number=name,
            contact_person=name,
            address="Test",
            city=city,
            state="UP",
            latitude=latitude,
            longitude=81,
            verification_status=status,
        )
        BloodStock.objects.create(
            blood_bank=bank, blood_group="O+", blood_component="RBC", available_units=units
        )

    def search(self, **params):
        response = self.client.get(reverse("nearby_blood_banks"), {**self.query, **params})
        self.assertEqual(response.status_code, 200)
        return response.context

    def test_distance_order_and_eligible_inventory(self):
        self.add_bank("Far", 28)
        self.add_bank("Near", 27)
        self.add_bank("Short", 27, units=1)
        self.add_bank("Unverified", 27, status="Pending")
        self.add_bank("Inactive", 27, active=False)
        results = self.search(latitude=27, longitude=81)["page_obj"]
        self.assertEqual([r["bank_name"] for r in results], ["Near", "Far"])
        self.assertEqual(results[0]["distance"], 0)
        self.assertAlmostEqual(results[1]["distance"], 111.2, delta=0.1)

    def test_city_fallback_without_gps(self):
        self.add_bank("Local", None)
        self.add_bank("Other", 27, city="Kanpur")
        context = self.search(city=" lucknow ")
        self.assertFalse(context["location_used"])
        self.assertEqual([r["bank_name"] for r in context["page_obj"]], ["Local"])
        self.assertIsNone(context["page_obj"][0]["distance"])

    def test_partial_location_is_rejected(self):
        context = self.search(latitude=27)
        self.assertFalse(context["searched"])
        self.assertTrue(context["form"].non_field_errors())

    def test_radius_filters_unknown_and_distant_banks(self):
        self.add_bank("Near", 27.01)
        self.add_bank("Far", 28)
        self.add_bank("Unknown", None)
        response = self.client.post(reverse("nearby_blood_banks"), {
            **self.query, "latitude": 27, "longitude": 81, "radius": 5,
        })
        self.assertContains(response, "1 matching BloodNet bank within 5 km")
        self.assertContains(response, "1.11")
        self.assertNotContains(response, "Unknown")
        self.assertNotContains(response, "Far")

    def test_directory_counts_each_branch_once_and_supports_pin(self):
        self.add_bank("Local", 27)
        bank = BloodBank.objects.get()
        bank.pincode = "226001"
        bank.save()
        BloodStock.objects.create(blood_bank=bank, blood_group="A+", blood_component="RBC", available_units=3)
        self.assertEqual(self.search(blood_group="", bank_name="226001")["total_records"], 1)
        self.assertEqual(self.search(bank_name="226002")["total_records"], 0)
        self.assertEqual(self.search(bank_name="LOC")["total_records"], 1)
        BloodStock.objects.all().delete()
        self.assertEqual(self.search(blood_group="", blood_component="", required_units=1)["total_records"], 1)
        self.assertEqual(self.search()["total_records"], 0)

    def test_radius_requires_gps(self):
        self.assertIn("radius", self.search(radius=10)["form"].errors)


class AddressSearchTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.addCleanup(cache.clear)

    def test_matches_are_validated_and_cached(self):
        from io import BytesIO
        from unittest.mock import patch

        data = b'[{"lat":"26.8","lon":"80.9","address":{"postcode":"226001"}},{"lat":"99","lon":"0"}]'
        with patch("core.views.urlopen") as lookup:
            lookup.return_value = BytesIO(data)
            for _ in range(2):
                response = self.client.post(reverse("address_search"), {"address": "Lucknow"})
                self.assertEqual(response.status_code, 200)
                matches = response.json()["matches"]
                self.assertEqual(len(matches), 1)
                self.assertEqual(matches[0]["pincode"], "226001")
            lookup.assert_called_once()

    def test_provider_failure_and_empty_address(self):
        from unittest.mock import patch

        url = reverse("address_search")
        self.assertEqual(self.client.post(url, {"address": " "}).status_code, 400)
        with patch("core.views.urlopen", side_effect=TimeoutError):
            self.assertEqual(self.client.post(url, {"address": "Lucknow"}).status_code, 503)
