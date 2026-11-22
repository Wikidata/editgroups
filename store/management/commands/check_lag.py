import os

from django.core.management.base import BaseCommand, CommandError

from store.models import Edit


class Command(BaseCommand):
    MAX_SECONDS = 3000
    help = f"Exits with 1 if current lag is too big (default: {MAX_SECONDS})"

    def handle(self, *args, **options):
        try:
            max_lag = int(os.getenv("CHECK_LAG_MAX_SECONDS", self.MAX_SECONDS))
        except (ValueError, TypeError):
            max_lag = self.MAX_SECONDS
        lag = Edit.current_lag().total_seconds()
        print(f"Current lag: {lag:.2f} seconds")
        if lag > max_lag:
            raise CommandError(f"Current lag is bigger than {max_lag}s")
