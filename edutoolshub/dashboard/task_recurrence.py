import calendar
from datetime import timedelta


def next_due_datetime(due, recurrence):
    """Advance a due datetime by one recurrence while retaining wall time."""
    if due is None:
        return None
    if recurrence == "daily":
        return due + timedelta(days=1)
    if recurrence == "weekly":
        return due + timedelta(days=7)
    if recurrence == "monthly":
        next_month = due.month % 12 + 1
        next_year = due.year + (due.month == 12)
        last_day = calendar.monthrange(next_year, next_month)[1]
        return due.replace(
            year=next_year, month=next_month, day=min(due.day, last_day)
        )
    return due
