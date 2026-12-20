from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import BloodStock
from core.services import check_stock_alert


class Command(BaseCommand):
    help = "Synchronize blood stock alert states."

    def handle(self, *args, **options):

        checked = 0

        changed = 0

        stock_ids = BloodStock.objects.values_list("pk", flat=True).iterator()

        for stock_id in stock_ids:
            with transaction.atomic():
                stock_record = BloodStock.objects.select_for_update().filter(pk=stock_id).first()

                if stock_record is None:
                    continue

                previous_state = stock_record.alert_state

                check_stock_alert(stock_record)

                checked += 1

                if previous_state != stock_record.alert_state:
                    changed += 1

        self.stdout.write(
            self.style.SUCCESS(f"Synchronization complete. Checked: {checked}, Updated: {changed}")
        )
