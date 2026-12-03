"""Deterministic review scheduling, isolated behind a small replaceable interface."""

from datetime import timedelta
from django.utils import timezone

SCHEDULER_VERSION = "edutoolshub-sm2-v1"
RATINGS = {"again", "hard", "good", "easy"}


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
