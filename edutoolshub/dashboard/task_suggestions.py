from datetime import timedelta

from django.db.models import Case, Exists, F, IntegerField, OuterRef, Value, When
from django.utils import timezone

from .models import Todo, TodoDependency


def next_task_for(user, now=None):
    """Return the top unblocked task for the user, using urgency then priority."""
    now = now or timezone.now()
    unfinished_prerequisite = TodoDependency.objects.filter(
        todo_id=OuterRef("pk"), prerequisite__is_finished=False
    )
    return (
        Todo.objects.filter(
            user=user, is_archived=False, is_finished=False
        )
        .annotate(has_unfinished_prerequisite=Exists(unfinished_prerequisite))
        .filter(has_unfinished_prerequisite=False)
        .annotate(
            urgency=Case(
                When(due__lt=now, then=Value(0)),
                When(due__lte=now + timedelta(days=2), then=Value(1)),
                When(due__isnull=False, then=Value(2)),
                default=Value(3),
                output_field=IntegerField(),
            )
        )
        .order_by(
            "urgency",
            "-priority",
            F("due").asc(nulls_last=True),
            "estimated_minutes",
            "pk",
        )
        .first()
    )


def task_suggestion_reason(task, now=None):
    now = now or timezone.now()
    if task.due and task.due < now:
        return "This task is overdue."
    if task.due and task.due <= now + timedelta(days=2):
        return "Due within the next two days."
    if task.priority == 4:
        return "This is your highest-priority unblocked task."
    return "This is an available task with the strongest priority and timing."
