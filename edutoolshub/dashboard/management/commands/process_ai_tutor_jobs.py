"""Process durable tutor jobs outside the browser request."""

import time

from django.core.management.base import BaseCommand

from dashboard.ai_jobs import process_ai_tutor_jobs


class Command(BaseCommand):
    help = "Process queued AI tutor requests. Use --loop for a long-running worker."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=10, help="Maximum jobs per batch (1-100).")
        parser.add_argument("--loop", action="store_true", help="Keep polling for new work.")
        parser.add_argument("--poll-seconds", type=int, default=5)

    def handle(self, *args, **options):
        poll_interval_seconds = max(1, min(options["poll_seconds"], 60))
        keep_polling = options["loop"]
        while True:
            processed_count = process_ai_tutor_jobs(options["limit"])
            if processed_count:
                self.stdout.write(f"Processed {processed_count} AI tutor job(s).")
            elif not keep_polling:
                self.stdout.write("No queued AI tutor jobs.")

            if not keep_polling:
                return

            time.sleep(poll_interval_seconds)
