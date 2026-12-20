from django import forms

from .models import COMPONENT, GROUP, BloodStock


class NearbyBloodBankForm(forms.Form):
    blood_group = forms.ChoiceField(choices=[("", "All groups"), *GROUP], required=False)
    blood_component = forms.ChoiceField(choices=[("", "All components"), *COMPONENT], required=False)
    bank_name = forms.CharField(max_length=150, required=False, label="Bank name or PIN")
    radius = forms.TypedChoiceField(
        label="Distance", required=False, coerce=int,
        choices=[("", "Any distance"), *[(n, f"Within {n} km") for n in (2, 5, 10, 25, 50, 100)]],
    )

    required_units = forms.IntegerField(min_value=1, max_value=2147483647, initial=1)

    city = forms.CharField(max_length=100, required=False)

    latitude = forms.FloatField(
        min_value=-90, max_value=90, required=False, widget=forms.HiddenInput()
    )

    longitude = forms.FloatField(
        min_value=-180, max_value=180, required=False, widget=forms.HiddenInput()
    )

    def clean(self):

        cleaned_data = super().clean()

        latitude = cleaned_data.get("latitude")
        longitude = cleaned_data.get("longitude")

        if (latitude is None) != (longitude is None):
            raise forms.ValidationError("Both location coordinates are required.")

        if cleaned_data.get("radius") and latitude is None:
            self.add_error("radius", "Use your location to filter by distance.")
        return cleaned_data


class DonationStockProcessForm(forms.Form):
    whole_blood = forms.IntegerField(
        label="Whole Blood Units", min_value=0, initial=0, required=False
    )

    rbc = forms.IntegerField(label="RBC Units", min_value=0, initial=0, required=False)

    plasma = forms.IntegerField(label="Plasma Units", min_value=0, initial=0, required=False)

    platelets = forms.IntegerField(label="Platelet Units", min_value=0, initial=0, required=False)

    medical_clearance = forms.BooleanField(
        label=(
            "I confirm that required medical screening and blood processing have been completed."
        ),
        required=True,
    )

    remarks = forms.CharField(
        label="Medical Screening and Processing Remarks",
        min_length=10,
        max_length=2000,
        widget=forms.Textarea(
            attrs={
                "rows": 4,
                "placeholder": ("Record screening, processing and inventory clearance details."),
            }
        ),
    )

    def __init__(self, *args, donation, **kwargs):

        super().__init__(*args, **kwargs)

        self.donation = donation

        component_fields = ["whole_blood", "rbc", "plasma", "platelets"]

        for field_name in component_fields:
            self.fields[field_name].max_value = donation.donated_units

            self.fields[field_name].widget.attrs.update(
                {"min": 0, "max": donation.donated_units, "step": 1}
            )

    def clean(self):

        cleaned_data = super().clean()

        component_mapping = {
            "whole_blood": "Whole_Blood",
            "rbc": "RBC",
            "plasma": "Plasma",
            "platelets": "Platelets",
        }

        components = {}

        for field_name, component_name in component_mapping.items():
            quantity = cleaned_data.get(field_name) or 0

            if quantity > self.donation.donated_units:
                self.add_error(field_name, "Units cannot exceed original donated units.")

            if quantity > 0:
                components[component_name] = quantity

        if not components:
            raise forms.ValidationError("Enter units for at least one blood component.")

        if "Whole_Blood" in components and len(components) > 1:
            raise forms.ValidationError(
                "Whole blood and processed components cannot be recorded together."
            )

        cleaned_data["components"] = components

        return cleaned_data


class StockAdjustmentForm(forms.ModelForm):
    operation = forms.ChoiceField(
        choices=[
            ("add", "Add units"),
            ("remove", "Remove expired, damaged or incorrectly recorded units"),
        ]
    )
    available_units = forms.IntegerField(label="Units to change", min_value=1, max_value=2147483647)
    reason = forms.CharField(
        max_length=300,
        required=False,
        help_text="Required when removing stock. Do not include patient details.",
    )

    class Meta:
        model = BloodStock
        fields = ["blood_group", "blood_component", "operation", "available_units", "reason"]

    def clean(self):
        data = super().clean()
        if data.get("operation") == "remove" and not data.get("reason"):
            self.add_error("reason", "Explain why these units are being removed.")
        return data
