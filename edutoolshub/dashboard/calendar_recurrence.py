"""Expand persisted weekly/monthly events for display without creating rows."""

import calendar
from datetime import datetime, timedelta
from datetime import timezone as datetime_timezone

from django.utils import timezone


def _unique_local_datetime(value, zone):
    """Attach a zone only when the local wall time maps to exactly one instant."""
    first = value.replace(tzinfo=zone, fold=0)
    second = value.replace(tzinfo=zone, fold=1)
    if first.astimezone(datetime_timezone.utc).astimezone(zone).replace(tzinfo=None) != value:
        raise ValueError("That date contains a local time skipped by a daylight-saving change.")
    if second.astimezone(datetime_timezone.utc).astimezone(zone).replace(tzinfo=None) != value:
        raise ValueError("That date contains a local time skipped by a daylight-saving change.")
    if first.utcoffset() != second.utcoffset():
        raise ValueError("That date contains an ambiguous local time because clocks change. Choose another date.")
    return first


def reschedule_event_series(event, target_date, zone=None):
    """Move an event and its recurring series to a local date, preserving wall times."""
    zone = zone or timezone.get_current_timezone()
    local_start = timezone.localtime(event.starts_at, zone)
    local_end = timezone.localtime(event.ends_at, zone)
    date_offset = target_date - local_start.date()
    new_start = datetime.combine(target_date, local_start.timetz().replace(tzinfo=None))
    new_end_date = local_end.date() + date_offset
    new_end = datetime.combine(new_end_date, local_end.timetz().replace(tzinfo=None))
    event.starts_at = _unique_local_datetime(new_start, zone)
    event.ends_at = _unique_local_datetime(new_end, zone)
    if event.ends_at <= event.starts_at:
        raise ValueError("The event end must remain after its start.")
    event.save(update_fields=["starts_at", "ends_at"])
    return event


def _monthly_occurrence(event_start, months_after):
    month_index = event_start.month - 1 + months_after
    year = event_start.year + month_index // 12
    month = month_index % 12 + 1
    day = min(event_start.day, calendar.monthrange(year, month)[1])
    return event_start.replace(year=year, month=month, day=day)


def event_occurrences(event, range_start, range_end):
    """Yield event/start/end tuples whose intervals overlap the aware range."""
    local_start = timezone.localtime(event.starts_at)
    duration = event.ends_at - event.starts_at
    if event.recurrence == "none":
        if event.starts_at < range_end and event.ends_at > range_start:
            yield event, event.starts_at, event.ends_at
        return

    if event.recurrence == "weekly":
        weeks_from_start = max(0, (range_start.date() - local_start.date()).days // 7 - 1)
        occurrence = local_start + timedelta(weeks=weeks_from_start)
        while occurrence + duration <= range_start:
            occurrence += timedelta(weeks=1)
    elif event.recurrence == "monthly":
        months_after_start = max(
            0,
            (range_start.year - local_start.year) * 12
            + range_start.month - local_start.month - 1,
        )
        occurrence = _monthly_occurrence(local_start, months_after_start)
        while occurrence + duration <= range_start:
            months_after_start += 1
            occurrence = _monthly_occurrence(local_start, months_after_start)
    else:
        return

    count = 0
    while occurrence < range_end and count < 10000:
        yield event, occurrence, occurrence + duration
        if event.recurrence == "weekly":
            occurrence += timedelta(weeks=1)
        else:
            months_after_start += 1
            occurrence = _monthly_occurrence(local_start, months_after_start)
        count += 1
