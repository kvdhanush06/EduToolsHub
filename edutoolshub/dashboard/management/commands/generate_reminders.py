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
        created_count = 0
        user_preferences = UserPreferences.objects.select_related("user").iterator()
        for user_preference in user_preferences:
            created_count += self._process_user(user_preference, now)
        self.stdout.write(self.style.SUCCESS(f"Created {created_count} reminder(s)."))

    def _process_user(self, user_preference, now):
        user = user_preference.user
        user_timezone = self._user_timezone(user_preference.timezone)
        local_current_time = timezone.localtime(now, user_timezone)
        reminder_window_end = now + timedelta(minutes=user_preference.reminder_minutes)
        upcoming = self._upcoming_reminders(user_preference, user, now, reminder_window_end)
        overdue = self._overdue_reminders(user_preference, user, now)
        created_count = 0
        with transaction.atomic():
            created_count += self._create_upcoming_notifications(user, upcoming)
            created_count += self._create_overdue_notifications(user, overdue)
            if (user_preference.study_reminders or user_preference.daily_summary
                    or user_preference.weekly_summary):
                created_count += self._create_study_notifications(
                    user_preference, user, user_timezone, local_current_time
                )
        return created_count

    @staticmethod
    def _user_timezone(timezone_name):
        try:
            return ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError):
            return timezone.get_default_timezone()

    @staticmethod
    def _upcoming_reminders(preference, user, now, window_end):
        reminders = []
        if preference.task_reminders:
            reminders.extend(("task", row.pk, row.title, row.due) for row in Todo.objects.filter(
                user=user, is_archived=False, is_finished=False,
                due__gt=now, due__lte=window_end,
            ))
        if preference.homework_reminders:
            reminders.extend(("homework", row.pk, row.title, row.due) for row in HomeWork.objects.filter(
                user=user, is_finished=False, due__gt=now, due__lte=window_end,
            ))
        if preference.exam_reminders:
            reminders.extend(("exam", row.pk, row.title, row.starts_at) for row in CalendarEvent.objects.filter(
                user=user, category="exam", starts_at__gt=now, starts_at__lte=window_end,
            ))
        if preference.calendar_event_reminders:
            reminders.extend(("event", row.pk, row.title, row.starts_at) for row in CalendarEvent.objects.filter(
                user=user, starts_at__gt=now, starts_at__lte=window_end,
            ).exclude(category="exam"))
        return reminders

    @staticmethod
    def _overdue_reminders(preference, user, now):
        reminders = []
        if preference.task_reminders:
            reminders.extend(("task", row.pk, row.title, row.due) for row in Todo.objects.filter(
                user=user, is_archived=False, is_finished=False, due__lte=now,
            ))
        if preference.homework_reminders:
            reminders.extend(("homework", row.pk, row.title, row.due) for row in HomeWork.objects.filter(
                user=user, is_finished=False, due__lte=now,
            ))
        return reminders

    @staticmethod
    def _create_upcoming_notifications(user, reminders):
        created_count = 0
        for kind, source_id, title, due_at in reminders:
            _, was_created = Notification.objects.get_or_create(
                user=user,
                source_key=f"{kind}:{source_id}:{due_at.isoformat()}",
                defaults={
                    "kind": kind,
                    "message": (f"{title} starts soon." if kind in {"exam", "event"}
                                else f"{title} is due soon."),
                    "scheduled_for": due_at,
                },
            )
            created_count += int(was_created)
        return created_count

    @staticmethod
    def _create_overdue_notifications(user, reminders):
        created_count = 0
        for kind, source_id, title, due_at in reminders:
            _, was_created = Notification.objects.get_or_create(
                user=user,
                source_key=f"overdue:{kind}:{source_id}",
                defaults={"kind": "overdue", "message": f"{title} is overdue.", "scheduled_for": due_at},
            )
            created_count += int(was_created)
        return created_count

    @staticmethod
    def _create_study_notifications(preference, user, user_timezone, local_current_time):
        local_date = local_current_time.date()
        day_start = datetime.combine(local_date, time.min, tzinfo=user_timezone)
        next_day_start = datetime.combine(local_date + timedelta(days=1), time.min, tzinfo=user_timezone)
        sessions_today = StudySession.objects.filter(
            user=user, started_at__gte=day_start, started_at__lt=next_day_start,
            is_active=False, ended_at__isnull=False,
        )
        minutes_today = sum(session.duration_seconds for session in sessions_today) // 60
        created_count = 0

        if preference.study_reminders:
            reminder_time = preference.preferred_study_start or time(18, 0)
            if local_current_time.time() >= reminder_time and minutes_today == 0:
                _, was_created = Notification.objects.get_or_create(
                    user=user,
                    source_key=f"study-reminder:{local_date.isoformat()}",
                    defaults={
                        "kind": "study",
                        "message": "You have not logged study time today. Start a focused session when you can.",
                        "scheduled_for": datetime.combine(local_date, reminder_time, tzinfo=user_timezone),
                    },
                )
                created_count += int(was_created)

        summary_time = preference.preferred_study_end or time(20, 0)
        if preference.daily_summary and local_current_time.time() >= summary_time:
            _, was_created = Notification.objects.get_or_create(
                user=user,
                source_key=f"daily-summary:{local_date.isoformat()}",
                defaults={
                    "kind": "summary",
                    "message": f"You logged {minutes_today} minutes of study today.",
                    "scheduled_for": datetime.combine(local_date, summary_time, tzinfo=user_timezone),
                },
            )
            created_count += int(was_created)

        if (preference.weekly_summary and local_current_time.weekday() == 6
                and local_current_time.time() >= summary_time):
            week_start_date = local_date - timedelta(days=local_current_time.weekday())
            week_start = datetime.combine(week_start_date, time.min, tzinfo=user_timezone)
            week_sessions = StudySession.objects.filter(
                user=user, started_at__gte=week_start, started_at__lt=next_day_start,
                is_active=False, ended_at__isnull=False,
            )
            minutes_this_week = sum(session.duration_seconds for session in week_sessions) // 60
            _, was_created = Notification.objects.get_or_create(
                user=user,
                source_key=f"weekly-summary:{week_start_date.isoformat()}",
                defaults={
                    "kind": "summary",
                    "message": f"You logged {minutes_this_week} minutes of study this week.",
                    "scheduled_for": datetime.combine(local_date, summary_time, tzinfo=user_timezone),
                },
            )
            created_count += int(was_created)
        return created_count
