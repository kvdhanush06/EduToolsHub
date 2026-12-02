from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from dashboard.models import CalendarEvent, HomeWork, Notification, Todo, UserPreferences


class Command(BaseCommand):
    help = "Create idempotent in-app reminders for upcoming work and exams."

    def handle(self, *args, **options):
        now = timezone.now()
        created = 0
        preferences = UserPreferences.objects.select_related("user").iterator()
        for preference in preferences:
            user = preference.user
            window_end = now + timedelta(minutes=preference.reminder_minutes)
            candidates = []
            if preference.task_reminders:
                candidates.extend(
                    ("task", item.pk, item.title, item.due)
                    for item in Todo.objects.filter(
                        user=user, is_archived=False, is_finished=False,
                        due__gt=now, due__lte=window_end,
                    )
                )
            if preference.homework_reminders:
                candidates.extend(
                    ("homework", item.pk, item.title, item.due)
                    for item in HomeWork.objects.filter(
                        user=user, is_finished=False, due__gt=now, due__lte=window_end,
                    )
                )
            if preference.exam_reminders:
                candidates.extend(
                    ("exam", item.pk, item.title, item.starts_at)
                    for item in CalendarEvent.objects.filter(
                        user=user, category="exam", starts_at__gt=now,
                        starts_at__lte=window_end,
                    )
                )
            overdue = []
            if preference.task_reminders:
                overdue.extend(
                    ("task", item.pk, item.title, item.due)
                    for item in Todo.objects.filter(
                        user=user, is_archived=False, is_finished=False,
                        due__lte=now,
                    )
                )
            if preference.homework_reminders:
                overdue.extend(
                    ("homework", item.pk, item.title, item.due)
                    for item in HomeWork.objects.filter(user=user, is_finished=False, due__lte=now)
                )
            with transaction.atomic():
                for kind, pk, title, due in candidates:
                    _record, was_created = Notification.objects.get_or_create(
                        user=user,
                        source_key=f"{kind}:{pk}:{due.isoformat()}",
                        defaults={
                            "kind": kind,
                            "message": f"{title} is due soon.",
                            "scheduled_for": due,
                        },
                    )
                    created += int(was_created)
                for kind, pk, title, due in overdue:
                    _record, was_created = Notification.objects.get_or_create(
                        user=user,
                        source_key=f"overdue:{kind}:{pk}",
                        defaults={
                            "kind": "overdue",
                            "message": f"{title} is overdue.",
                            "scheduled_for": due,
                        },
                    )
                    created += int(was_created)
        self.stdout.write(self.style.SUCCESS(f"Created {created} reminder(s)."))
