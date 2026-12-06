"""Durable tutor jobs processed by the `process_ai_tutor_jobs` command."""

import json
import logging
from datetime import timedelta

from django.db import DatabaseError, transaction
from django.utils import timezone

from .ai_services import (
    AIProviderUnavailable,
    generate_tutor_answer,
    parse_flashcard_draft_output,
    parse_note_cited_output,
    parse_quiz_draft_output,
)
from .models import AIStudyJob


logger = logging.getLogger(__name__)
STALE_JOB_AFTER = timedelta(minutes=2)
MAX_BATCH_SIZE = 100


def _claim_next_job(now):
    with transaction.atomic():
        AIStudyJob.objects.filter(
            status="processing", updated_at__lt=now - STALE_JOB_AFTER,
        ).update(
            status="failed", failure_code="worker_interrupted", updated_at=now,
        )
        job_id = AIStudyJob.objects.filter(status="pending").order_by(
            "created_at", "pk",
        ).values_list("pk", flat=True).first()
        if job_id is None:
            return None
        updated_count = AIStudyJob.objects.filter(pk=job_id, status="pending").update(
            status="processing", failure_code="", updated_at=now,
        )
        return job_id if updated_count == 1 else None


def process_ai_tutor_jobs(limit=10):
    """Claim and process a bounded batch; duplicate claims are conditionally rejected."""
    try:
        limit = max(1, min(int(limit), MAX_BATCH_SIZE))
    except (TypeError, ValueError):
        limit = 10
    processed = 0
    for _ in range(limit):
        now = timezone.now()
        try:
            job_id = _claim_next_job(now)
        except DatabaseError:
            logger.warning("AI tutor job could not be claimed")
            break
        if job_id is None:
            break
        job = AIStudyJob.objects.get(pk=job_id)
        try:
            answer_options = {}
            if job.context_title:
                answer_options.update(
                    context_title=job.context_title,
                    context_text=job.context_text,
                )
            if job.response_style != "clear":
                answer_options["response_style"] = job.response_style
            answer = generate_tutor_answer(job.question, **answer_options)
            if job.response_style == "flashcard_draft":
                answer = json.dumps(
                    {"cards": parse_flashcard_draft_output(answer)}, ensure_ascii=False,
                )
                citations = []
            elif job.response_style == "quiz_draft":
                answer = json.dumps(parse_quiz_draft_output(answer), ensure_ascii=False)
                citations = []
            elif job.response_style in {"summarize_note", "key_concepts"}:
                answer, citations = parse_note_cited_output(answer, job.context_text)
            else:
                citations = []
        except AIProviderUnavailable:
            AIStudyJob.objects.filter(pk=job_id, status="processing").update(
                status="failed", failure_code="provider_unavailable", updated_at=timezone.now(),
            )
        except Exception as exc:
            logger.warning("AI tutor job failed (%s)", type(exc).__name__)
            AIStudyJob.objects.filter(pk=job_id, status="processing").update(
                status="failed", failure_code="provider_unavailable", updated_at=timezone.now(),
            )
        else:
            AIStudyJob.objects.filter(pk=job_id, status="processing").update(
                status="complete", answer=answer, answer_citations=citations,
                failure_code="", updated_at=timezone.now(),
            )
        processed += 1
    return processed


def purge_expired_ai_study_jobs(now=None):
    """Remove tutor prompts/results after the documented 30-day retention window."""
    now = now or timezone.now()
    deleted, _details = AIStudyJob.objects.filter(
        created_at__lt=now - timedelta(days=30),
    ).delete()
    return deleted
