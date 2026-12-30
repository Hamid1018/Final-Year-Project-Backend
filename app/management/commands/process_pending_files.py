import time
from django.conf import settings
from django.core.management.base import BaseCommand
from app.tasks import claim_and_process_pending_files


class Command(BaseCommand):
    help = "S2-41: Process Pending uploaded files once or on a configured interval."

    def add_arguments(self, parser):
        parser.add_argument(
            '--once',
            action='store_true',
            help='Run one processing cycle and exit (useful for cron / Task Scheduler).',
        )

    def handle(self, *args, **options):
        interval = getattr(settings, 'FILE_PROCESSING_INTERVAL_SECONDS', 60)

        if options['once']:
            results = claim_and_process_pending_files()
            self.stdout.write(self.style.SUCCESS(f"Processed {len(results)} file(s)."))
            return

        self.stdout.write(
            self.style.SUCCESS(f"Starting file processor loop (interval: {interval}s). Ctrl+C to stop.")
        )
        while True:
            results = claim_and_process_pending_files()
            if results:
                self.stdout.write(f"Processed {len(results)} file(s).")
            time.sleep(interval)