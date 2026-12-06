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
            user = user_preference.user
            try:
                user_timezone = ZoneInfo(user_preference.timezone)
            except (ZoneInfoNotFoundError, ValueError):
                user_timezone = timezone.get_default_timezone()
            local_current_time = timezone.localtime(now, user_timezone)
            reminder_window_end = now + timedelta(minutes=user_preference.reminder_minutes)
            upcoming_reminders = []
            if user_preference.task_reminders:
                upcoming_reminders.extend(
                    ("task", task.pk, task.title, task.due)
                    for task in Todo.objects.filter(
                        user=user, is_archived=False, is_finished=False,
                        due__gt=now, due__lte=reminder_window_end,
                    )
                )
            if user_preference.homework_reminders:
                upcoming_reminders.extend(
                    ("homework", homework.pk, homework.title, homework.due)
                    for homework in HomeWork.objects.filter(
                        user=user,
                        is_finished=False,
                        due__gt=now,
                        due__lte=reminder_window_end,
                    )
                )
            if user_preference.exam_reminders:
                upcoming_reminders.extend(
                    ("exam", event.pk, event.title, event.starts_at)
                    for event in CalendarEvent.objects.filter(
                        user=user, category="exam", starts_at__gt=now,
                        starts_at__lte=reminder_window_end,
                    )
                )
            if user_preference.calendar_event_reminders:
                upcoming_reminders.extend(
                    ("event", event.pk, event.title, event.starts_at)
                    for event in CalendarEvent.objects.filter(
                        user=user,
                        starts_at__gt=now,
                        starts_at__lte=reminder_window_end,
                    ).exclude(category="exam")
                )
            overdue_reminders = []
            if user_preference.task_reminders:
                overdue_reminders.extend(
                    ("task", task.pk, task.title, task.due)
                    for task in Todo.objects.filter(
                        user=user,
                        is_archived=False,
                        is_finished=False,
                        due__lte=now,
                    )
                )
            if user_preference.homework_reminders:
                overdue_reminders.extend(
                    ("homework", homework.pk, homework.title, homework.due)
                    for homework in HomeWork.objects.filter(user=user, is_finished=False, due__lte=now)
                )
            with transaction.atomic():
                for source_kind, source_id, title, due_at in upcoming_reminders:
                    _, was_created = Notification.objects.get_or_create(
                        user=user,
                        source_key=f"{source_kind}:{source_id}:{due_at.isoformat()}",
                        defaults={
                            "kind": source_kind,
                            "message": (
                                f"{title} starts soon."
                                if source_kind in {"exam", "event"}
                                else f"{title} is due soon."
                            ),
                            "scheduled_for": due_at,
                        },
                    )
                    created_count += int(was_created)
                for source_kind, source_id, title, due_at in overdue_reminders:
                    _, was_created = Notification.objects.get_or_create(
                        user=user,
                        source_key=f"overdue:{source_kind}:{source_id}",
                        defaults={
                            "kind": "overdue",
                            "message": f"{title} is overdue.",
                            "scheduled_for": due_at,
                        },
                    )
                    created_count += int(was_created)

                if (
                    user_preference.study_reminders
                    or user_preference.daily_summary
                    or user_preference.weekly_summary
                ):
                    local_date = local_current_time.date()
                    local_day_start = datetime.combine(local_date, time.min, tzinfo=user_timezone)
                    next_local_day_start = datetime.combine(
                        local_date + timedelta(days=1), time.min, tzinfo=user_timezone
                    )
                    completed_sessions_today = StudySession.objects.filter(
                        user=user,
                        started_at__gte=local_day_start,
                        started_at__lt=next_local_day_start,
                        is_active=False,
                        ended_at__isnull=False,
                    )
                    study_minutes_today = sum(
                        session.duration_seconds for session in completed_sessions_today
                    ) // 60
                    if user_preference.study_reminders:
                        reminder_time = user_preference.preferred_study_start or time(18, 0)
                        if local_current_time.time() >= reminder_time and study_minutes_today == 0:
                            _, was_created = Notification.objects.get_or_create(
                                user=user,
                                source_key=f"study-reminder:{local_date.isoformat()}",
                                defaults={
                                    "kind": "study",
                                    "message": "You have not logged study time today. Start a focused session when you can.",
                                    "scheduled_for": datetime.combine(
                                        local_date, reminder_time, tzinfo=user_timezone
                                    ),
                                },
                            )
                            created_count += int(was_created)

                    summary_time = user_preference.preferred_study_end or time(20, 0)
                    if user_preference.daily_summary and local_current_time.time() >= summary_time:
                        _, was_created = Notification.objects.get_or_create(
                            user=user,
                            source_key=f"daily-summary:{local_date.isoformat()}",
                            defaults={
                                "kind": "summary",
                                "message": f"You logged {study_minutes_today} minutes of study today.",
                                "scheduled_for": datetime.combine(local_date, summary_time, tzinfo=user_timezone),
                            },
                        )
                        created_count += int(was_created)

                    if (
                        user_preference.weekly_summary
                        and local_current_time.weekday() == 6
                        and local_current_time.time() >= summary_time
                    ):
                        week_start_date = local_date - timedelta(days=local_current_time.weekday())
                        week_start = datetime.combine(week_start_date, time.min, tzinfo=user_timezone)
                        week_end = next_local_day_start
                        week_sessions = StudySession.objects.filter(
                            user=user,
                            started_at__gte=week_start,
                            started_at__lt=week_end,
                            is_active=False,
                            ended_at__isnull=False,
                        )
                        study_minutes_this_week = sum(
                            session.duration_seconds for session in week_sessions
                        ) // 60
                        _, was_created = Notification.objects.get_or_create(
                            user=user,
                            source_key=f"weekly-summary:{week_start_date.isoformat()}",
                            defaults={
                                "kind": "summary",
                                "message": f"You logged {study_minutes_this_week} minutes of study this week.",
                                "scheduled_for": datetime.combine(local_date, summary_time, tzinfo=user_timezone),
                            },
                        )
                        created_count += int(was_created)
        self.stdout.write(
            self.style.SUCCESS(f"Created {created_count} reminder(s).")
        )
