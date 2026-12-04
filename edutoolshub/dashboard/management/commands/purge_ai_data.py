"""Purge expired AI rate-limit counters and tutor prompts/results."""

from django.core.management.base import BaseCommand

from dashboard.ai_jobs import purge_expired_ai_study_jobs
from dashboard.ai_rate_limits import purge_expired_ai_request_buckets


class Command(BaseCommand):
    help = "Purge hashed AI request counters older than two days and tutor data older than 30 days."

    def handle(self, *args, **options):
        buckets = purge_expired_ai_request_buckets()
        jobs = purge_expired_ai_study_jobs()
        self.stdout.write(self.style.SUCCESS(
            f"Deleted {buckets} expired AI request buckets and {jobs} expired tutor jobs."
        ))
