"""Expand persisted weekly/monthly events for display without creating rows."""

import calendar
from datetime import timedelta

from django.utils import timezone


def _monthly_occurrence(base, offset):
    month_index = base.month - 1 + offset
    year = base.year + month_index // 12
    month = month_index % 12 + 1
    day = min(base.day, calendar.monthrange(year, month)[1])
    return base.replace(year=year, month=month, day=day)


def event_occurrences(event, range_start, range_end):
    """Yield event/start/end tuples whose intervals overlap the aware range."""
    base = timezone.localtime(event.starts_at)
    duration = event.ends_at - event.starts_at
    if event.recurrence == "none":
        if event.starts_at < range_end and event.ends_at > range_start:
            yield event, event.starts_at, event.ends_at
        return

    if event.recurrence == "weekly":
        weeks = max(0, (range_start.date() - base.date()).days // 7 - 1)
        occurrence = base + timedelta(weeks=weeks)
        while occurrence + duration <= range_start:
            occurrence += timedelta(weeks=1)
    elif event.recurrence == "monthly":
        months = max(0, (range_start.year - base.year) * 12 + range_start.month - base.month - 1)
        occurrence = _monthly_occurrence(base, months)
        while occurrence + duration <= range_start:
            months += 1
            occurrence = _monthly_occurrence(base, months)
    else:
        return

    count = 0
    while occurrence < range_end and count < 10000:
        yield event, occurrence, occurrence + duration
        if event.recurrence == "weekly":
            occurrence += timedelta(weeks=1)
        else:
            months += 1
            occurrence = _monthly_occurrence(base, months)
        count += 1
