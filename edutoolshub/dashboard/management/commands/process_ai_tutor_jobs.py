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
        poll_seconds = max(1, min(options["poll_seconds"], 60))
        while True:
            count = process_ai_tutor_jobs(options["limit"])
            if count:
                self.stdout.write(f"Processed {count} AI tutor job(s).")
            elif not options["loop"]:
                self.stdout.write("No queued AI tutor jobs.")
                return
            if not options["loop"]:
                return
            time.sleep(poll_seconds)
