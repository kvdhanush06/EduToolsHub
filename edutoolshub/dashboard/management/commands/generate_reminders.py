from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from dashboard.models import (
    CalendarEvent, HomeWork, Notification, StudySession, Todo, UserPreferences,
)


class Command(BaseCommand):
    help = "Create idempotent in-app reminders for upcoming work and exams."

    def handle(self, *args, **options):
        now = timezone.now()
        created = 0
        preferences = UserPreferences.objects.select_related("user").iterator()
        for preference in preferences:
            user = preference.user
            try:
                user_timezone = ZoneInfo(preference.timezone)
            except (ZoneInfoNotFoundError, ValueError):
                user_timezone = timezone.get_default_timezone()
            local_now = timezone.localtime(now, user_timezone)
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
            if preference.calendar_event_reminders:
                candidates.extend(
                    ("event", item.pk, item.title, item.starts_at)
                    for item in CalendarEvent.objects.filter(
                        user=user, starts_at__gt=now, starts_at__lte=window_end,
                    ).exclude(category="exam")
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
                            "message": f"{title} starts soon." if kind in {"exam", "event"} else f"{title} is due soon.",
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

                if preference.study_reminders or preference.daily_summary or preference.weekly_summary:
                    local_date = local_now.date()
                    day_start = datetime.combine(local_date, time.min, tzinfo=user_timezone)
                    next_day_start = datetime.combine(
                        local_date + timedelta(days=1), time.min, tzinfo=user_timezone
                    )
                    day_sessions = StudySession.objects.filter(
                        user=user, started_at__gte=day_start, started_at__lt=next_day_start,
                        is_active=False, ended_at__isnull=False,
                    )
                    day_minutes = sum(session.duration_seconds for session in day_sessions) // 60
                    if preference.study_reminders:
                        reminder_time = preference.preferred_study_start or time(18, 0)
                        if local_now.time() >= reminder_time and day_minutes == 0:
                            _record, was_created = Notification.objects.get_or_create(
                                user=user,
                                source_key=f"study-reminder:{local_date.isoformat()}",
                                defaults={
                                    "kind": "study",
                                    "message": "You have not logged study time today. Start a focused session when you can.",
                                    "scheduled_for": datetime.combine(local_date, reminder_time, tzinfo=user_timezone),
                                },
                            )
                            created += int(was_created)

                    summary_time = preference.preferred_study_end or time(20, 0)
                    if preference.daily_summary and local_now.time() >= summary_time:
                        _record, was_created = Notification.objects.get_or_create(
                            user=user,
                            source_key=f"daily-summary:{local_date.isoformat()}",
                            defaults={
                                "kind": "summary",
                                "message": f"You logged {day_minutes} minutes of study today.",
                                "scheduled_for": datetime.combine(local_date, summary_time, tzinfo=user_timezone),
                            },
                        )
                        created += int(was_created)

                    if preference.weekly_summary and local_now.weekday() == 6 and local_now.time() >= summary_time:
                        week_start_date = local_date - timedelta(days=local_now.weekday())
                        week_start = datetime.combine(week_start_date, time.min, tzinfo=user_timezone)
                        week_end = next_day_start
                        week_sessions = StudySession.objects.filter(
                            user=user, started_at__gte=week_start, started_at__lt=week_end,
                            is_active=False, ended_at__isnull=False,
                        )
                        week_minutes = sum(session.duration_seconds for session in week_sessions) // 60
                        _record, was_created = Notification.objects.get_or_create(
                            user=user,
                            source_key=f"weekly-summary:{week_start_date.isoformat()}",
                            defaults={
                                "kind": "summary",
                                "message": f"You logged {week_minutes} minutes of study this week.",
                                "scheduled_for": datetime.combine(local_date, summary_time, tzinfo=user_timezone),
                            },
                        )
                        created += int(was_created)
        self.stdout.write(self.style.SUCCESS(f"Created {created} reminder(s)."))
