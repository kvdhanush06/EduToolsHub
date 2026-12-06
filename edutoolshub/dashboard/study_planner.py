"""Deadline-aware study plan suggestions over the user's existing workload."""

from datetime import datetime, time, timedelta
import hashlib
from types import SimpleNamespace

from django.utils import timezone

from .calendar_recurrence import _unique_local_datetime, event_occurrences


def _blocked_event_ranges(events, now, range_end, zone):
    blocked = []
    with timezone.override(zone):
        for event in events:
            blocked.extend(
                (start.astimezone(zone), end.astimezone(zone))
                for _source_event, start, end in event_occurrences(event, now, range_end)
            )
    return blocked


def _study_candidates(tasks, assignments, events):
    candidates = []
    for task in tasks:
        if task.due is not None:
            already_planned = sum(
                event.planned_minutes for event in events
                if getattr(event, "planned_task_id", None) == task.pk
            )
            candidates.append((
                task.due, task.priority, task.mastery_rating or 6,
                "task", task, already_planned,
            ))
    for assignment in assignments:
        already_planned = sum(
            event.planned_minutes for event in events
            if getattr(event, "planned_homework_id", None) == assignment.pk
        )
        candidates.append((
            assignment.due, assignment.priority, assignment.mastery_rating or 6,
            "assignment", assignment, already_planned,
        ))
    candidates.sort(key=lambda entry: (entry[0], entry[1], entry[2], entry[3], entry[4].pk))
    return candidates


def _candidate_slots(
    *, due_at, priority, item_kind, work_item, already_planned, now, zone,
    horizon_days, slot_minutes, available_start, available_end, blocked,
    earliest_day_offset=0,
):
    deadline = due_at.astimezone(zone)
    schedule_by = deadline - timedelta(hours=12)
    effort = max(0, int(work_item.estimated_minutes or 0) - already_planned)
    if effort <= 0 or schedule_by <= now:
        return []

    suggested_slots = []
    remaining = effort
    for offset in range(earliest_day_offset, horizon_days + 1):
        if remaining <= 0:
            break
        day = now.date() + timedelta(days=offset)
        try:
            day_start = _unique_local_datetime(datetime.combine(day, available_start), zone)
            day_end = _unique_local_datetime(datetime.combine(day, available_end), zone)
        except ValueError:
            # Do not invent an instant when a preferred wall time is skipped
            # or repeated by a local daylight-saving transition.
            continue
        # Keep enough lead time for the learner to accept a suggestion before
        # its start time becomes stale during the normal page interaction.
        cursor = max(day_start, now + timedelta(minutes=5))
        day_end = min(day_end, schedule_by)
        if cursor >= day_end:
            continue
        day_blocks = sorted(
            (start, end) for start, end in blocked
            if start < day_end and end > cursor
        )
        while cursor < day_end and remaining > 0:
            collision = next(
                ((start, end) for start, end in day_blocks if start < cursor + timedelta(minutes=1) and end > cursor),
                None,
            )
            if collision:
                cursor = max(cursor, collision[1])
                continue
            next_start = min(
                (start for start, _end in day_blocks if start > cursor),
                default=day_end,
            )
            free_minutes = int((min(day_end, next_start) - cursor).total_seconds() // 60)
            duration = min(slot_minutes, remaining, free_minutes)
            if duration < min(15, remaining):
                cursor = next_start if next_start < day_end else day_end
                continue
            end = cursor + timedelta(minutes=duration)
            # A plan must not suggest an ambiguous or nonexistent local time.
            try:
                safe_start = _unique_local_datetime(cursor.replace(tzinfo=None), zone)
                safe_end = _unique_local_datetime(end.replace(tzinfo=None), zone)
            except ValueError:
                cursor = next_start if next_start < day_end else day_end
                continue
            confidence = (
                f"self-rated confidence {work_item.mastery_rating}/5"
                if 1 <= work_item.mastery_rating <= 5 else "confidence not rated"
            )
            reason = (
                f"Due {deadline.strftime('%b')} {deadline.day} · priority {priority}; "
                f"{confidence}; estimated effort {effort} min with a 12-hour buffer"
            )
            slot = {
                "kind": item_kind,
                "item_id": work_item.pk,
                "title": work_item.title,
                "due_at": due_at,
                "minutes": duration,
                "starts_at": safe_start,
                "ends_at": safe_end,
                "reason": reason,
            }
            # Identify a suggestion by its source, local day, and sequence.
            # Exact wall-clock values include the current second for today's
            # first slot, which made a dismiss/accept token go stale on reload.
            suggestion_key_source = (
                f"{work_item.user_id}:{item_kind}:{work_item.pk}:"
                f"{safe_start.date().isoformat()}:{len(suggested_slots)}"
            )
            slot["study_plan_key"] = hashlib.sha256(
                suggestion_key_source.encode("utf-8")
            ).hexdigest()
            suggested_slots.append(slot)
            blocked.append((safe_start, safe_end))
            day_blocks.append((safe_start, safe_end))
            day_blocks.sort()
            remaining -= duration
            cursor = safe_end

    if remaining == 0:
        return suggested_slots
    # Partial plans can mislead users into thinking the deadline is covered.
    # Keep this item unscheduled and release its tentative slots for others.
    for slot in suggested_slots:
        blocked.remove((slot["starts_at"], slot["ends_at"]))
    return []


def build_flashcard_review_suggestion(
    *, user_id, review_count, events, existing_suggestions, now, zone,
    available_start=None, available_end=None, horizon_days=14,
    earliest_day_offset=0,
):
    """Suggest one safe calendar slot for a bounded due-review queue."""
    if review_count <= 0:
        return None
    available_start = available_start or time(9, 0)
    available_end = available_end or time(17, 0)
    if available_end <= available_start or not 0 <= earliest_day_offset <= horizon_days <= 31:
        return None

    now = now.astimezone(zone)
    due_at = _unique_local_datetime(
        datetime.combine(now.date() + timedelta(days=horizon_days + 1), time.min), zone,
    )
    review_minutes = min(50, max(15, review_count * 2))
    work_item = SimpleNamespace(
        pk=review_count,
        user_id=user_id,
        title="Flashcard review session",
        mastery_rating=0,
        estimated_minutes=review_minutes,
    )
    range_end = _unique_local_datetime(
        datetime.combine(now.date() + timedelta(days=horizon_days + 1), time.min), zone,
    )
    blocked = _blocked_event_ranges(events, now, range_end, zone)
    for suggestion in existing_suggestions:
        blocked.append((suggestion["starts_at"], suggestion["ends_at"]))
    suggestions = _candidate_slots(
        due_at=due_at,
        priority=1,
        item_kind="flashcard_review",
        work_item=work_item,
        already_planned=0,
        now=now,
        zone=zone,
        horizon_days=horizon_days,
        slot_minutes=60,
        available_start=available_start,
        available_end=available_end,
        blocked=blocked,
        earliest_day_offset=earliest_day_offset,
    )
    if suggestions:
        suggestions[0]["reason"] = (
            f"{review_count} due review cards fit the daily review target; "
            f"the session reserves about {review_minutes} minutes at two minutes per card, "
            "with a 15-minute minimum and a 50-minute cap"
        )
        return suggestions[0]
    return None


def build_study_plan(
    *, tasks, assignments, events, now, zone, available_start=None, available_end=None,
    horizon_days=14, slot_minutes=50,
):
    """Return explainable local-time suggestions without mutating user data.

    Work is ordered by deadline and then priority. Only complete estimated effort is
    planned; items that cannot fit before their deadline are left unscheduled. The
    caller must obtain owner-scoped querysets and require a separate user action to
    persist any suggested session.
    """
    if not 1 <= horizon_days <= 31 or not 15 <= slot_minutes <= 120:
        raise ValueError("Study plan horizon or session length is outside safe bounds.")
    available_start = available_start or time(9, 0)
    available_end = available_end or time(17, 0)
    if available_end <= available_start:
        return []

    now = now.astimezone(zone)
    range_end = _unique_local_datetime(
        datetime.combine(now.date() + timedelta(days=horizon_days + 1), time.min), zone
    )
    blocked = _blocked_event_ranges(events, now, range_end, zone)

    plan = []
    for due_at, priority, _mastery_rating, item_kind, work_item, already_planned in _study_candidates(
        tasks, assignments, events
    ):
        plan.extend(_candidate_slots(
            due_at=due_at,
            priority=priority,
            item_kind=item_kind,
            work_item=work_item,
            already_planned=already_planned,
            now=now,
            zone=zone,
            horizon_days=horizon_days,
            slot_minutes=slot_minutes,
            available_start=available_start,
            available_end=available_end,
            blocked=blocked,
        ))
    return sorted(plan, key=lambda slot: (slot["starts_at"], slot["due_at"], slot["item_id"], slot["kind"]))
