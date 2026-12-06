"""Database-backed, cross-worker AI request counters without raw IP storage."""

import hashlib
import hmac
import logging
from datetime import timezone as datetime_timezone, timedelta

from django.conf import settings
from django.db import DatabaseError, transaction
from django.db.models import F
from django.utils import timezone

from .models import AIRequestBucket


logger = logging.getLogger(__name__)


def _scope_hash(scope):
    return hmac.new(
        str(settings.SECRET_KEY).encode("utf-8"),
        scope.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def consume_ai_request(user_id, remote_addr, now=None):
    """Atomically consume user and ingress-IP minute/day budgets.

    Only keyed digests are stored. The caller must supply a proxy-sanitized
    `REMOTE_ADDR`; untrusted forwarded headers must not be used as the source.
    A database error fails closed so a provider request cannot bypass limits.
    """
    if not user_id:
        return False
    now = (now or timezone.now()).astimezone(datetime_timezone.utc)
    minute_start = now.replace(second=0, microsecond=0)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    ip_address = (remote_addr or "unknown").strip()[:128] or "unknown"
    buckets = [
        (f"user:{user_id}", "minute", minute_start,
         getattr(settings, "AI_USER_REQUESTS_PER_MINUTE", 3)),
        (f"user:{user_id}", "day", day_start,
         getattr(settings, "AI_USER_REQUESTS_PER_DAY", 20)),
        (f"ip:{ip_address}", "minute", minute_start,
         getattr(settings, "AI_IP_REQUESTS_PER_MINUTE", 10)),
        (f"ip:{ip_address}", "day", day_start,
         getattr(settings, "AI_IP_REQUESTS_PER_DAY", 100)),
    ]
    allowed = True
    try:
        with transaction.atomic():
            for scope, window, start, limit in buckets:
                bucket, _created = AIRequestBucket.objects.get_or_create(
                    scope_hash=_scope_hash(scope), window=window,
                    window_start=start, defaults={"request_count": 0},
                )
                AIRequestBucket.objects.filter(pk=bucket.pk).update(
                    request_count=F("request_count") + 1,
                )
                bucket.refresh_from_db(fields=["request_count"])
                if bucket.request_count > max(1, int(limit)):
                    allowed = False
    except (DatabaseError, ValueError, TypeError):
        logger.warning("AI request limit could not be recorded; request denied")
        return False
    return allowed


def purge_expired_ai_request_buckets(now=None):
    """Remove hashed rate-limit records older than two days."""
    now = (now or timezone.now()).astimezone(datetime_timezone.utc)
    cutoff = now - timedelta(days=2)
    deleted, _details = AIRequestBucket.objects.filter(window_start__lt=cutoff).delete()
    return deleted
