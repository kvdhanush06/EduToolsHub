"""Deterministic review schedulers behind a replaceable interface."""

from datetime import timedelta, timezone as datetime_timezone
import json
import math
import re

from django.utils import timezone

SCHEDULER_VERSION = "edutoolshub-sm2-v1"
FSRS_SCHEDULER_VERSION = "fsrs-6.3.4"
RATINGS = {"again", "hard", "good", "easy"}
FSRS_RATINGS = {"again": "Again", "hard": "Hard", "good": "Good", "easy": "Easy"}


def parse_learning_steps(value):
    """Parse bounded comma-separated intervals such as ``1m, 10m, 1h``."""
    if not isinstance(value, str):
        raise ValueError("Enter learning steps as comma-separated values like 1m, 10m.")
    if not value.strip():
        return ()
    step_values = [step.strip().lower() for step in value.split(",")]
    if len(step_values) > 6 or any(not step for step in step_values):
        raise ValueError("Enter up to six non-empty learning steps.")
    steps = []
    for step_value in step_values:
        step_match = re.fullmatch(r"([1-9][0-9]{0,3})(m|h|d)", step_value)
        if not step_match:
            raise ValueError("Use positive minute, hour, or day values such as 1m, 10m, or 1d.")
        amount, unit = int(step_match.group(1)), step_match.group(2)
        duration = timedelta(**{
            "m": {"minutes": amount}, "h": {"hours": amount}, "d": {"days": amount}
        }[unit])
        if duration > timedelta(days=365):
            raise ValueError("Each learning step must be no longer than 365 days.")
        steps.append(duration)
    return tuple(steps)


def build_fsrs_scheduler(preferences):
    """Build the maintained FSRS scheduler from account-local preferences."""
    from fsrs import Scheduler

    return Scheduler(
        desired_retention=float(preferences.flashcard_desired_retention),
        learning_steps=parse_learning_steps(preferences.flashcard_learning_steps),
        relearning_steps=parse_learning_steps(preferences.flashcard_relearning_steps),
        maximum_interval=preferences.flashcard_max_interval_days,
    )


def next_fsrs_schedule(card, rating, preferences, reviewed_at=None, history=()):
    """Review a persisted FSRS state or bootstrap it by replaying immutable ratings."""
    from fsrs import Card, Rating

    if rating not in RATINGS:
        raise ValueError("Unsupported review rating.")
    scheduler = build_fsrs_scheduler(preferences)
    if card.fsrs_state:
        fsrs_card = Card.from_json(json.dumps(card.fsrs_state))
    else:
        fsrs_card = Card(
            card_id=card.pk,
            due=card.created_at.astimezone(datetime_timezone.utc),
        )
        history_start = card.fsrs_history_start_at
        for review in history:
            if review.rating not in RATINGS or (
                history_start and review.reviewed_at < history_start
            ):
                continue
            fsrs_card, _ = scheduler.review_card(
                fsrs_card,
                getattr(Rating, FSRS_RATINGS[review.rating]),
                review_datetime=review.reviewed_at.astimezone(datetime_timezone.utc),
            )
        # Opt-in leaves an existing next-due value untouched until this review.
        fsrs_card.due = card.due_at.astimezone(datetime_timezone.utc)

    reviewed_at = reviewed_at or timezone.now()
    fsrs_card, _ = scheduler.review_card(
        fsrs_card,
        getattr(Rating, FSRS_RATINGS[rating]),
        review_datetime=reviewed_at.astimezone(datetime_timezone.utc),
    )
    due_at = fsrs_card.due.astimezone(datetime_timezone.utc)
    interval_days = min(
        preferences.flashcard_max_interval_days,
        max(1, math.ceil((due_at - reviewed_at).total_seconds() / 86400)),
    )
    return {
        "due_at": due_at,
        "interval_days": interval_days,
        "fsrs_state": json.loads(fsrs_card.to_json()),
    }


def next_schedule(card, rating, reviewed_at=None, max_interval_days=3650):
    if rating not in RATINGS:
        raise ValueError("Unsupported review rating.")
    if not isinstance(max_interval_days, int) or not 1 <= max_interval_days <= 3650:
        raise ValueError("Maximum interval must be from 1 to 3650 days.")
    ease = card.ease_factor
    repetitions = card.repetitions
    interval = card.interval_days
    if rating == "again":
        repetitions, interval = 0, 0
        ease = max(130, ease - 20)
    elif rating == "hard":
        repetitions += 1
        interval = max(1, round(max(interval, 1) * 1.2))
        ease = max(130, ease - 15)
    elif rating == "good":
        interval = 1 if repetitions == 0 else (6 if repetitions == 1 else max(1, round(interval * ease / 100)))
        repetitions += 1
    else:
        interval = 4 if repetitions == 0 else (8 if repetitions == 1 else max(2, round(interval * (ease + 30) / 100)))
        repetitions += 1
        ease = min(350, ease + 15)
    reviewed_at = reviewed_at or timezone.now()
    interval = min(interval, max_interval_days)
    return {"interval_days": interval, "ease_factor": ease,
            "repetitions": repetitions, "due_at": reviewed_at + timedelta(days=interval)}
