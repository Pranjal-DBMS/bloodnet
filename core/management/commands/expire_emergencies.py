from django.core.management.base import BaseCommand

from core.services import expire_emergency_requests


class Command(BaseCommand):
    help = "Expire emergency requests whose required time has passed"

    def handle(self, *args, **options):

        expired_count = expire_emergency_requests()

        self.stdout.write(self.style.SUCCESS(f"{expired_count} emergency request(s) expired."))
