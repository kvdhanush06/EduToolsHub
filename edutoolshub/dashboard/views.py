import copy
import hashlib
import json
import logging
import tempfile
import uuid
import zipfile
import calendar as month_calendar
from datetime import date, datetime, time, timedelta, timezone as datetime_timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import Count, F, Max, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Lower, TruncDate, TruncWeek
from django.core.paginator import Paginator
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import FileResponse, Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.utils.decorators import method_decorator
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import generic
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .calendar_recurrence import event_occurrences, reschedule_event_series
from .ai_services import ai_provider_is_configured
from .ai_rate_limits import consume_ai_request
from .flashcard_code import fenced_code_content
from .flashcard_cloze import cloze_prompt, has_cloze_markup
from .forms import (
    AIFlashcardApprovalForm,
    AIQuizApprovalForm,
    AIQuestionForm,
    AccountDeletionForm,
    CalendarEventForm,
    CalendarEventRescheduleForm,
    CalendarImportForm,
    ConversationLengthForm,
    ConversationMassForm,
    ConversionForm,
    DashboardCustomizationForm,
    DashboardForm,
    FlashcardForm,
    FlashcardRescheduleForm,
    GeneratedFlashcardDeleteForm,
    HomeWorkForm,
    HomeworkAttachmentForm,
    HomeworkStepForm,
    NoteAttachmentForm,
    NoteFolderForm,
    NotesForm,
    OnboardingForm,
    PracticeQuestionForm,
    PracticeQuizForm,
    StudyGoalForm,
    StudySessionForm,
    ToDoForm,
    TodoDependencyForm,
    TodoSubtaskForm,
    UserPreferencesForm,
    UserRegistrationForm,
)
from .ics_import import MAX_ICS_BYTES, parse_ics_events
from .markdown_service import render_markdown
from .models import (
    AIStudyJob,
    CalendarEvent,
    DataImportConfirmation,
    Flashcard,
    FlashcardReview,
    HomeWork,
    HomeworkAttachment,
    HomeworkStep,
    NoteAttachment,
    NoteFolder,
    NoteLink,
    Notes,
    NoteRevision,
    Notification,
    PracticeQuestion,
    PracticeQuiz,
    QuizAttempt,
    SavedResource,
    StudyGoal,
    StudySession,
    Todo,
    TodoDependency,
    TodoSubtask,
    UserPreferences,
)
from .search_query import filter_all_tokens, fuzzy_search
from .services import (
    convert_length,
    convert_mass,
    lookup_dictionary,
    lookup_wikipedia,
    search_all_resources,
    search_books,
    search_youtube,
)
from .spaced_repetition import (
    FSRS_SCHEDULER_VERSION,
    SCHEDULER_VERSION,
    next_fsrs_schedule,
    next_schedule,
)
from .study_planner import build_flashcard_review_suggestion, build_study_plan
from .task_dependencies import create_task_dependency
from .task_recurrence import next_due_datetime
from .task_suggestions import next_task_for, task_suggestion_reason
from .templatetags.resource_tags import external_url


LIST_PAGE_SIZE = 20
FLASHCARD_REVIEW_QUEUE_LIMIT = 50
MAX_ACCOUNT_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_ACCOUNT_ARCHIVE_MEMBERS = 1000
MAX_ACCOUNT_ARCHIVE_RECORDS = 50000
logger = logging.getLogger(__name__)

MAX_ICS_EXPORT_EVENTS = 5000
MAX_ICS_EXPORT_BYTES = 5 * 1024 * 1024
MAX_QUESTIONS_PER_QUIZ = 100


def _safe_attachment_filename(filename):
    basename = Path(filename).name
    safe_characters = (
        character if character >= " " and character not in "\x7f\\/" else "_"
        for character in basename
    )
    return "".join(safe_characters)[:255]


@require_GET
def health(request):
    """Expose only application/database readiness, without environment details."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except DatabaseError:
        logger.warning("Health check database probe failed")
        response = JsonResponse({"status": "unavailable"}, status=503)
    else:
        response = JsonResponse({"status": "ok"})
    response["Cache-Control"] = "no-store"
    response["X-Robots-Tag"] = "noindex, nofollow"
    return response


def custom_404(request, exception):
    return render(request, "404.html", status=404)


def custom_500(request):
    return render(request, "500.html", status=500)


DATA_ARCHIVE_MODELS = [
    ("note_folders", NoteFolder),
    ("notes", Notes),
    ("homework", HomeWork),
    ("tasks", Todo),
    ("task_subtasks", TodoSubtask),
    ("task_dependencies", TodoDependency),
    ("homework_steps", HomeworkStep),
    ("preferences", UserPreferences),
    ("study_sessions", StudySession),
    ("saved_resources", SavedResource),
    ("calendar_events", CalendarEvent),
    ("study_goals", StudyGoal),
    ("notifications", Notification),
    ("flashcards", Flashcard),
    ("flashcard_reviews", FlashcardReview),
    ("quizzes", PracticeQuiz),
    ("quiz_questions", PracticeQuestion),
    ("quiz_attempts", QuizAttempt),
    ("note_revisions", NoteRevision),
    ("note_links", NoteLink),
    ("ai_tutor_jobs", AIStudyJob),
]


def _export_model_records(user):
    """Serialize every user-owned model row with portable in-archive IDs."""
    model_queries = [
        ("note_folders", NoteFolder, {"user": user}),
        ("notes", Notes, {"user": user}),
        ("homework", HomeWork, {"user": user}),
        ("tasks", Todo, {"user": user}),
        ("task_subtasks", TodoSubtask, {"todo__user": user}),
        ("task_dependencies", TodoDependency, {"todo__user": user, "prerequisite__user": user}),
        ("homework_steps", HomeworkStep, {"homework__user": user}),
        ("preferences", UserPreferences, {"user": user}),
        ("study_sessions", StudySession, {"user": user}),
        ("saved_resources", SavedResource, {"user": user}),
        ("calendar_events", CalendarEvent, {"user": user}),
        ("study_goals", StudyGoal, {"user": user}),
        ("notifications", Notification, {"user": user}),
        ("flashcards", Flashcard, {"user": user}),
        ("flashcard_reviews", FlashcardReview, {"card__user": user}),
        ("quizzes", PracticeQuiz, {"user": user}),
        ("quiz_questions", PracticeQuestion, {"quiz__user": user}),
        ("quiz_attempts", QuizAttempt, {"user": user, "quiz__user": user}),
        ("note_revisions", NoteRevision, {"note__user": user}),
        ("note_links", NoteLink, {"user": user, "source__user": user, "target__user": user}),
        ("ai_tutor_jobs", AIStudyJob, {"user": user}),
    ]
    records = {}
    for key, model, filters in model_queries:
        rows = []
        related_fields = [
            field.name for field in model._meta.concrete_fields
            if field.is_relation and field.name != "user"
        ]
        for instance in model.objects.filter(**filters).select_related(*related_fields).order_by("pk"):
            fields = {}
            for field in model._meta.concrete_fields:
                if field.primary_key or field.name == "user":
                    continue
                value = getattr(instance, field.attname)
                if field.is_relation and value is not None:
                    related = getattr(instance, field.name)
                    if hasattr(related, "user_id") and related.user_id != user.pk:
                        if not field.null:
                            fields = None
                            break
                        value = None
                if hasattr(value, "isoformat"):
                    value = value.isoformat()
                elif isinstance(value, Decimal):
                    value = str(value)
                fields[field.name] = value
            if fields is None:
                continue
            rows.append({"id": instance.pk, "fields": fields})
        records[key] = rows
    return records


def _page(request, queryset):
    """Return a bounded page of a user's list, tolerating invalid page input."""
    return Paginator(queryset, LIST_PAGE_SIZE).get_page(request.GET.get("page"))


def _requested_completion_state(request, task_or_homework):
    """Return the explicit target state, or legacy toggle when omitted."""
    if "is_finished" not in request.POST:
        return not bool(task_or_homework.is_finished)
    value = request.POST.get("is_finished")
    if value not in {"0", "1"}:
        return None
    return value == "1"


def home(request):
    context = {
        "username": request.user.username if request.user.is_authenticated else None
    }
    if request.user.is_authenticated:
        preferences, _created = UserPreferences.objects.get_or_create(user=request.user)
        today = timezone.localdate()
        task_queryset = Todo.objects.filter(user=request.user, is_archived=False)
        homework_queryset = HomeWork.objects.filter(user=request.user)
        today_tasks = task_queryset.filter(is_finished=False).filter(
            Q(due__date=today) | Q(due__isnull=True)
        ).order_by("due", "-priority", "pk")[:8]
        task_counts = task_queryset.aggregate(
            total=Count("pk"), done=Count("pk", filter=Q(is_finished=True))
        )
        homework_counts = homework_queryset.aggregate(
            total=Count("pk"), done=Count("pk", filter=Q(is_finished=True))
        )
        week_start = today - timedelta(days=today.weekday())
        requested_history_weeks = request.GET.get("history_weeks", "4")
        history_weeks = int(requested_history_weeks) if requested_history_weeks in {"4", "12", "26"} else 4
        requested_workload_days = request.GET.get("workload_days", "7")
        workload_days = int(requested_workload_days) if requested_workload_days in {"7", "30"} else 7
        workload_dates = [today + timedelta(days=offset) for offset in range(workload_days)]
        workload_end = workload_dates[-1]
        current_timezone = timezone.get_current_timezone()
        trend_week_starts = [
            week_start - timedelta(weeks=offset)
            for offset in range(history_weeks - 1, -1, -1)
        ]
        trend_start = timezone.make_aware(
            datetime.combine(trend_week_starts[0], time.min), current_timezone,
        )
        trend_end = timezone.make_aware(
            datetime.combine(today + timedelta(days=1), time.min), current_timezone,
        )
        trend_counts = {
            row["week_start"].date(): row["session_count"]
            for row in StudySession.objects.filter(
                user=request.user, is_active=False,
                started_at__gte=trend_start, started_at__lt=trend_end,
            ).annotate(
                week_start=TruncWeek("started_at", tzinfo=current_timezone),
            ).values("week_start").annotate(session_count=Count("pk"))
        }
        study_weekly_sessions = [
            {"week_start": week_start, "session_count": trend_counts.get(week_start, 0)}
            for week_start in trend_week_starts
        ]
        trend_peak = max((week["session_count"] for week in study_weekly_sessions), default=0)
        for week in study_weekly_sessions:
            week["bar_percent"] = round(week["session_count"] * 100 / trend_peak) if trend_peak else 0
        task_workload = {
            row["work_date"]: row
            for row in task_queryset.filter(
                is_finished=False,
                due__date__range=(today, workload_end),
            ).annotate(
                work_date=TruncDate("due", tzinfo=current_timezone),
            ).values("work_date").annotate(
                minutes=Sum("estimated_minutes"),
                count=Count("pk"),
            )
        }
        homework_workload = {
            row["work_date"]: row
            for row in homework_queryset.filter(
                is_archived=False,
                is_finished=False,
                due__date__range=(today, workload_end),
            ).annotate(
                work_date=TruncDate("due", tzinfo=current_timezone),
            ).values("work_date").annotate(
                minutes=Sum("estimated_minutes"),
                count=Count("pk"),
            )
        }
        weekly_workload = []
        for work_date in workload_dates:
            task_row = task_workload.get(work_date, {})
            homework_row = homework_workload.get(work_date, {})
            task_minutes = task_row.get("minutes") or 0
            homework_minutes = homework_row.get("minutes") or 0
            weekly_workload.append({
                "date": work_date,
                "task_minutes": task_minutes,
                "homework_minutes": homework_minutes,
                "total_minutes": task_minutes + homework_minutes,
                "task_count": task_row.get("count") or 0,
                "homework_count": homework_row.get("count") or 0,
            })
        workload_peak = max((day["total_minutes"] for day in weekly_workload), default=0)
        for day in weekly_workload:
            day["bar_percent"] = round(day["total_minutes"] * 100 / workload_peak) if workload_peak else 0
        study_seconds = 0
        for session in StudySession.objects.filter(
            user=request.user, is_active=False, started_at__date__gte=week_start,
            started_at__date__lte=today,
        ).only("started_at", "ended_at", "paused_seconds"):
            study_seconds += session.duration_seconds
        context.update({
            "dashboard_sections": set(preferences.dashboard_sections),
            "study_weekly_sessions": study_weekly_sessions,
            "study_history_weeks": history_weeks,
            "workload_days": workload_days,
            "today_tasks": today_tasks,
            "upcoming_homework": homework_queryset.filter(
                is_finished=False, due__date__gte=today
            ).order_by("due", "-priority", "pk")[:5],
            "overdue_homework": homework_queryset.filter(
                is_finished=False, due__date__lt=today
            ).order_by("due", "-priority", "pk")[:5],
            "recent_notes": Notes.objects.filter(user=request.user, is_archived=False)
                .order_by("-updated_at", "-pk")[:5],
            "recent_resources": SavedResource.objects.filter(
                user=request.user, last_accessed_at__isnull=False
            ).order_by("-last_accessed_at", "-pk")[:5],
            "weekly_study_minutes": study_seconds // 60,
            "weekly_workload": weekly_workload,
            "workload_peak": workload_peak,
            "active_study_session": StudySession.objects.filter(
                user=request.user, is_active=True
            ).first(),
            "important_deadlines": homework_queryset.filter(is_finished=False)
                .order_by("due", "-priority", "pk")[:5],
            "completion_stats": {
                "tasks_done": task_counts["done"],
                "tasks_total": task_counts["total"],
                "homework_done": homework_counts["done"],
                "homework_total": homework_counts["total"],
                "tasks_percent": round(task_counts["done"] * 100 / task_counts["total"])
                if task_counts["total"] else 0,
                "homework_percent": round(homework_counts["done"] * 100 / homework_counts["total"])
                if homework_counts["total"] else 0,
                "open_deadlines": homework_queryset.filter(
                    is_finished=False, due__date__gte=today
                ).count(),
            },
        })
    return render(request, "dashboard/home.html", context)


def pwa_manifest(request):
    response = HttpResponse(
        (settings.BASE_DIR / "static" / "manifest.webmanifest").read_text(encoding="utf-8"),
        content_type="application/manifest+json",
    )
    response["Cache-Control"] = "public, max-age=3600"
    return response


def service_worker(request):
    response = HttpResponse(
        (settings.BASE_DIR / "static" / "js" / "service-worker.js").read_text(encoding="utf-8"),
        content_type="application/javascript",
    )
    response["Service-Worker-Allowed"] = "/"
    response["Cache-Control"] = "no-cache"
    return response


def offline_page(request):
    return render(request, "dashboard/offline.html")


RECENT_NOTE_USER_SESSION_KEY = "recent_note_user_id"
RECENT_NOTE_IDS_SESSION_KEY = "recent_note_ids"
RECENT_NOTE_TRACK_LIMIT = 8
RECENT_NOTE_DISPLAY_LIMIT = 5


def _record_recent_note_access(request, note):
    if request.session.get(RECENT_NOTE_USER_SESSION_KEY) != request.user.pk:
        recent_ids = []
    else:
        recent_ids = request.session.get(RECENT_NOTE_IDS_SESSION_KEY, [])
        if not isinstance(recent_ids, list):
            recent_ids = []
    recent_ids = [
        note.pk,
        *(note_id for note_id in recent_ids
          if type(note_id) is int and note_id > 0 and note_id != note.pk),
    ][:RECENT_NOTE_TRACK_LIMIT]
    request.session[RECENT_NOTE_USER_SESSION_KEY] = request.user.pk
    request.session[RECENT_NOTE_IDS_SESSION_KEY] = recent_ids


def _recently_accessed_notes(request):
    if request.session.get(RECENT_NOTE_USER_SESSION_KEY) != request.user.pk:
        request.session[RECENT_NOTE_USER_SESSION_KEY] = request.user.pk
        request.session[RECENT_NOTE_IDS_SESSION_KEY] = []
        return []
    recent_ids = request.session.get(RECENT_NOTE_IDS_SESSION_KEY, [])
    if not isinstance(recent_ids, list):
        request.session[RECENT_NOTE_IDS_SESSION_KEY] = []
        return []
    safe_ids = []
    seen_ids = set()
    for note_id in recent_ids:
        if type(note_id) is int and note_id > 0 and note_id not in seen_ids:
            safe_ids.append(note_id)
            seen_ids.add(note_id)
    notes_by_id = Notes.objects.filter(
        user=request.user, is_archived=False, pk__in=safe_ids,
    ).in_bulk()
    return [notes_by_id[note_id] for note_id in safe_ids if note_id in notes_by_id][
        :RECENT_NOTE_DISPLAY_LIMIT
    ]


@login_required
def notes(request):
    if request.method == "POST":
        form = NotesForm(request.POST, user=request.user)
        if form.is_valid():
            note = form.save(commit=False)
            note.user = request.user
            note.save()
            messages.success(request, "Note added successfully")
            return redirect("notes")
        else:
            messages.error(request, "Please correct the errors below.")
    else:
        form = NotesForm(user=request.user)

    query = request.GET.get("q", "")[:200]
    archived = request.GET.get("archived") == "1"
    favorites_only = request.GET.get("favorites") == "1"
    queryset = Notes.objects.filter(user=request.user, is_archived=archived)
    if favorites_only:
        queryset = queryset.filter(is_favorite=True)
    raw_folder = request.GET.get("folder", "")
    folder_id = int(raw_folder) if raw_folder.isdecimal() and int(raw_folder) > 0 else None
    if folder_id:
        queryset = queryset.filter(folder_id=folder_id)
    category = request.GET.get("category", "")[:80].strip()
    tag = request.GET.get("tag", "")[:40].strip()
    if category:
        queryset = queryset.filter(category__iexact=category)
    if tag:
        normalized_tag = tag.casefold()
        queryset = queryset.extra(
            where=[
                "(',' || replace(lower(tags), ', ', ',') || ',') LIKE %s"
            ],
            params=[f"%,{normalized_tag},%"],
        )
    queryset = filter_all_tokens(queryset, query, ("title", "description"))
    queryset = queryset.order_by("-is_pinned", "-updated_at", "-pk")
    page_obj = _page(request, queryset)
    categories = (Notes.objects.filter(user=request.user, is_archived=archived)
                  .exclude(category="").order_by("category").values_list("category", flat=True).distinct())
    context = {
        "notes": page_obj, "page_obj": page_obj, "form": form, "query": query,
        "category": category, "tag": tag, "categories": categories, "archived": archived,
        "favorites_only": favorites_only,
        "folders": NoteFolder.objects.filter(user=request.user),
        "folder_id": folder_id,
        "recently_accessed_notes": _recently_accessed_notes(request) if not archived else [],
    }
    return render(request, "dashboard/notes.html", context)


@login_required
@require_POST
def archive_note(request, pk):
    note = get_object_or_404(Notes, pk=pk, user=request.user)
    action = request.POST.get("action")
    if action not in {"archive", "restore"}:
        return HttpResponseBadRequest("Invalid archive action.")
    note.is_archived = action == "archive"
    note.save(update_fields=["is_archived", "updated_at"])
    messages.success(request, "Note archived." if note.is_archived else "Note restored.")
    return redirect("notes")


@login_required
@require_POST
def pin_note(request, pk):
    note = get_object_or_404(Notes, pk=pk, user=request.user)
    action = request.POST.get("action")
    if action not in {"pin", "unpin"}:
        return HttpResponseBadRequest("Invalid pin action.")
    note.is_pinned = action == "pin"
    note.save(update_fields=["is_pinned", "updated_at"])
    messages.success(request, "Note pinned." if note.is_pinned else "Note unpinned.")
    return redirect("notes")


@login_required
@require_POST
def favorite_note(request, pk):
    note = get_object_or_404(Notes, pk=pk, user=request.user)
    note.is_favorite = not note.is_favorite
    note.save(update_fields=["is_favorite", "updated_at"])
    return redirect("notes")


@login_required
@require_POST
def create_note_folder(request):
    form = NoteFolderForm(request.POST)
    if form.is_valid():
        folder, created = NoteFolder.objects.get_or_create(
            user=request.user, name=form.cleaned_data["name"].strip()
        )
        messages.success(request, "Folder created." if created else "That folder already exists.")
        return redirect(f"{reverse('notes')}?folder={folder.pk}")
    messages.error(request, "Enter a folder name.")
    return redirect("notes")


@login_required
@require_POST
def delete_note(request, pk=None):
    # Only delete if the note belongs to the requesting user
    note = get_object_or_404(Notes, id=pk, user=request.user)
    note.delete()
    return redirect("notes")


@login_required
@require_http_methods(["GET", "POST"])
def edit_note(request, pk):
    note = get_object_or_404(Notes, id=pk, user=request.user)
    if request.method == "POST":
        with transaction.atomic():
            note = get_object_or_404(
                Notes.objects.select_for_update(), id=pk, user=request.user
            )
            previous_version = _note_revision_values(note)
            form = NotesForm(request.POST, instance=note, user=request.user)
            if form.is_valid():
                if form.has_changed():
                    NoteRevision.objects.create(
                        note=note, **previous_version,
                    )
                form.save()
                messages.success(request, "Note updated successfully")
                return redirect("notes-detail", pk=note.pk)
    else:
        form = NotesForm(instance=note, user=request.user)
    return render(request, "dashboard/note_edit.html", {"form": form, "note": note})


@login_required
@require_POST
def notes_preview(request):
    return JsonResponse({"html": render_markdown(request.POST.get("content", ""))})


@login_required
@require_POST
def upload_note_attachment(request, pk):
    note = get_object_or_404(Notes, pk=pk, user=request.user)
    form = NoteAttachmentForm(request.POST, request.FILES)
    if not form.is_valid():
        for error in form.errors.get("file", []):
            messages.error(request, str(error))
        return redirect("notes-detail", pk=note.pk)
    upload = form.cleaned_data["file"]
    original_name = _safe_attachment_filename(upload.name)
    attachment = NoteAttachment(
        note=note, file=upload, original_name=original_name,
        content_type=form.cleaned_data["content_type"], size=upload.size,
    )
    attachment.save()
    messages.success(request, "Attachment added to this note.")
    return redirect("notes-detail", pk=note.pk)


@login_required
def download_note_attachment(request, pk):
    attachment = get_object_or_404(
        NoteAttachment.objects.select_related("note"), pk=pk, note__user=request.user
    )
    safe_name = _safe_attachment_filename(attachment.original_name) or "attachment"
    response = FileResponse(
        attachment.file.open("rb"), as_attachment=True, filename=safe_name,
        content_type=attachment.content_type,
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Referrer-Policy"] = "no-referrer"
    return response


@login_required
def preview_note_image(request, pk):
    """Serve an owned, validated note image inline for flashcard recall."""
    attachment = get_object_or_404(
        NoteAttachment.objects.select_related("note"),
        pk=pk, note__user=request.user,
        content_type__in={"image/png", "image/jpeg", "image/webp"},
    )
    response = FileResponse(
        attachment.file.open("rb"), content_type=attachment.content_type,
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Referrer-Policy"] = "no-referrer"
    return response


@login_required
@require_POST
def delete_note_attachment(request, pk):
    attachment = get_object_or_404(
        NoteAttachment.objects.select_related("note"), pk=pk, note__user=request.user
    )
    note_pk = attachment.note_id
    attachment.delete()
    messages.success(request, "Attachment removed.")
    return redirect("notes-detail", pk=note_pk)


def _note_revision_values(note):
    return {
        "title": note.title,
        "description": note.description,
        "category": note.category,
        "tags": note.tags,
        "folder_name": note.folder.name if note.folder_id else "",
    }


@login_required
@require_POST
def restore_note_revision(request, pk, revision_pk):
    with transaction.atomic():
        note = get_object_or_404(
            Notes.objects.select_for_update(), pk=pk, user=request.user
        )
        revision = get_object_or_404(NoteRevision, pk=revision_pk, note=note)
        restored_folder = NoteFolder.objects.filter(
            user=request.user, name=revision.folder_name
        ).first() if revision.folder_name else None
        current_version = _note_revision_values(note)
        restored_version = {
            "title": revision.title,
            "description": revision.description,
            "category": revision.category,
            "tags": revision.tags,
            "folder_name": revision.folder_name,
        }
        if current_version != restored_version:
            NoteRevision.objects.create(note=note, **current_version)
            note.title = revision.title
            note.description = revision.description
            note.category = revision.category
            note.tags = revision.tags
            note.folder = restored_folder
            note.save()
    messages.success(request, "Earlier note version restored. The previous version is kept in history.")
    return redirect("notes-detail", pk=note.pk)


@method_decorator(login_required, name="dispatch")
class NotesDetailView(generic.DetailView):
    model = Notes
    context_object_name = "note"

    def get_queryset(self):
        return Notes.objects.filter(user=self.request.user)

    def get_context_data(self, **kwargs):
        _record_recent_note_access(self.request, self.object)
        context = super().get_context_data(**kwargs)
        context["rendered_content"] = render_markdown(self.object.description)
        context["revision_history"] = self.object.revisions.all()[:20]
        context["attachments"] = self.object.attachments.all()
        context["attachment_form"] = NoteAttachmentForm()
        links = NoteLink.objects.filter(user=self.request.user, source=self.object).select_related("target")
        context["related_notes"] = links
        current_tags = {tag.strip().casefold(): tag.strip() for tag in self.object.tags.split(",") if tag.strip()}
        current_category = self.object.category.strip().casefold()
        suggestions = []
        if current_tags or current_category:
            match_query = Q()
            if current_category:
                match_query |= Q(category__iexact=self.object.category.strip())
            for tag in current_tags.values():
                match_query |= (
                    Q(tags__iexact=tag)
                    | Q(tags__istartswith=f"{tag},")
                    | Q(tags__icontains=f", {tag},")
                    | Q(tags__iendswith=f", {tag}")
                )
            candidates = Notes.objects.filter(
                user=self.request.user, is_archived=False,
            ).exclude(pk=self.object.pk).exclude(
                pk__in=links.values_list("target_id", flat=True)
            ).filter(match_query).only("pk", "title", "category", "tags")
            for candidate in candidates:
                candidate_tags = {tag.strip().casefold(): tag.strip() for tag in candidate.tags.split(",") if tag.strip()}
                shared_tags = [current_tags[key] for key in current_tags.keys() & candidate_tags.keys()]
                same_category = bool(current_category and candidate.category.strip().casefold() == current_category)
                if shared_tags or same_category:
                    reason_parts = []
                    if shared_tags:
                        reason_parts.append(
                            f"Shared tag{'s' if len(shared_tags) > 1 else ''}: {', '.join(sorted(shared_tags, key=str.casefold))}"
                        )
                    if same_category:
                        reason_parts.append(f"Same category: {self.object.category.strip()}")
                    suggestions.append({
                        "note": candidate,
                        "reason": "; ".join(reason_parts),
                        "rank": (len(shared_tags), int(same_category)),
                    })
            suggestions.sort(key=lambda item: (
                -item["rank"][0], -item["rank"][1], item["note"].title.casefold(), item["note"].pk,
            ))
        context["suggested_related_notes"] = suggestions[:5]
        terms = list(current_tags.values())
        if self.object.category.strip():
            terms.append(self.object.category.strip())
        related_activity = []
        if terms:
            def matching_tags(field_name):
                query = Q()
                for tag in current_tags.values():
                    query |= (
                        Q(**{f"{field_name}__iexact": tag})
                        | Q(**{f"{field_name}__istartswith": f"{tag},"})
                        | Q(**{f"{field_name}__icontains": f", {tag},"})
                        | Q(**{f"{field_name}__iendswith": f", {tag}"})
                    )
                return query

            def suggestion_reason(labels, kind="shared label"):
                shared = sorted(
                    {label.strip().casefold() for label in labels if label.strip()}
                    & set(current_tags),
                )
                if shared:
                    return f"Shared tag: {', '.join(current_tags[tag] for tag in shared)}"
                if current_category and any(
                    label.strip().casefold() == current_category
                    for label in labels if label.strip()
                ):
                    return f"Same category: {self.object.category.strip()}"
                return f"Shared {kind}: {', '.join(terms)}"

            def section(label, queryset, route, labels_for, detail_for=lambda item: ""):
                entries = []
                for item in queryset[:5]:
                    labels = labels_for(item)
                    reason = suggestion_reason(labels)
                    entries.append({
                        "title": getattr(item, "title", "") or getattr(item, "subject", "Study session"),
                        "route": route,
                        "pk": item.pk if route != "study-mode" else None,
                        "reason": reason,
                        "detail": detail_for(item),
                    })
                if entries:
                    related_activity.append({"label": label, "items": entries})

            task_match = matching_tags("tags")
            for term in terms:
                task_match |= Q(category__iexact=term)
            section(
                "Tasks", Todo.objects.filter(
                    user=self.request.user, is_archived=False,
                ).filter(task_match).order_by("due", "-priority", "pk"),
                "edit-todo",
                lambda item: [item.category, *item.tags.split(",")],
                lambda item: item.get_status_display(),
            )

            homework_match = Q()
            for term in terms:
                homework_match |= Q(subject__iexact=term) | Q(course__iexact=term)
            section(
                "Assignments", HomeWork.objects.filter(
                    user=self.request.user, is_archived=False,
                ).filter(homework_match).order_by("due", "-priority", "pk"),
                "edit-homework",
                lambda item: [item.subject, item.course],
                lambda item: f"Due {timezone.localtime(item.due):%b %d, %Y}",
            )

            event_match = Q()
            for term in terms:
                event_match |= Q(category__iexact=term)
            section(
                "Calendar events", CalendarEvent.objects.filter(
                    user=self.request.user,
                ).filter(event_match).order_by("starts_at", "pk"),
                "calendar-event-edit", lambda item: [item.category],
                lambda item: timezone.localtime(item.starts_at).strftime("%b %d, %Y, %I:%M %p"),
            )

            resource_match = Q()
            for term in terms:
                resource_match |= Q(collection__iexact=term)
            section(
                "Saved resources", SavedResource.objects.filter(
                    user=self.request.user,
                ).filter(resource_match).order_by("-last_accessed_at", "-created_at", "pk"),
                "open-saved-resource", lambda item: [item.collection],
                lambda item: item.get_provider_display(),
            )

            study_match = Q()
            for term in terms:
                study_match |= Q(subject__iexact=term)
            section(
                "Study sessions", StudySession.objects.filter(
                    user=self.request.user, is_active=False,
                ).filter(study_match).order_by("-started_at", "-pk"),
                "study-mode", lambda item: [item.subject],
                lambda item: timezone.localtime(item.started_at).strftime("%b %d, %Y"),
            )

        flashcards = Flashcard.objects.filter(
            user=self.request.user, source_note=self.object, is_archived=False,
        ).order_by("due_at", "pk")[:5]
        if flashcards:
            related_activity.append({
                "label": "Flashcards from this note",
                "items": [{
                    "title": card.question[:120], "route": "flashcards", "pk": None,
                    "reason": "This note is the source note.", "detail": "",
                } for card in flashcards],
            })
        quizzes = PracticeQuiz.objects.filter(
            user=self.request.user, source_note=self.object,
        ).order_by("-created_at", "-pk")[:5]
        if quizzes:
            related_activity.append({
                "label": "Quizzes from this note",
                "items": [{
                    "title": quiz.title, "route": "practice-quiz", "pk": quiz.pk,
                    "reason": "This note is the source note.", "detail": "",
                } for quiz in quizzes],
            })
        context["related_activity"] = related_activity
        context["available_notes"] = Notes.objects.filter(
            user=self.request.user, is_archived=False
        ).exclude(pk=self.object.pk).exclude(
            pk__in=links.values_list("target_id", flat=True)
        ).order_by("title", "pk")
        return context


@login_required
@require_POST
def link_note(request, pk):
    note = get_object_or_404(Notes, pk=pk, user=request.user)
    raw_target = request.POST.get("target_note", "")
    if not raw_target.isdecimal() or int(raw_target) <= 0:
        return HttpResponseBadRequest("Choose a valid note.")
    target = get_object_or_404(Notes, pk=int(raw_target), user=request.user)
    if note.pk == target.pk:
        return HttpResponseBadRequest("A note cannot link to itself.")
    action = request.POST.get("action")
    if action == "link":
        NoteLink.objects.get_or_create(user=request.user, source=note, target=target)
    elif action == "unlink":
        NoteLink.objects.filter(user=request.user, source=note, target=target).delete()
    else:
        return HttpResponseBadRequest("Choose link or unlink.")
    return redirect("notes-detail", pk=note.pk)


@login_required
def homework(request):
    if request.method == "POST":
        form = HomeWorkForm(request.POST)
        if form.is_valid():
            homework_item = form.save(commit=False)
            homework_item.user = request.user
            with transaction.atomic():
                homework_item.save()
                if homework_item.is_finished:
                    _ensure_homework_successor(homework_item)
            messages.success(request, "Homework added successfully")
            return redirect("homework")
        else:
            messages.error(request, "Please correct the errors below.")
    else:
        form = HomeWorkForm()

    query = request.GET.get("q", "")[:200]
    archived = request.GET.get("archived") == "1"
    queryset = HomeWork.objects.filter(user=request.user, is_archived=archived).prefetch_related(
        "attachments"
    ).order_by("pk")
    queryset = filter_all_tokens(queryset, query, ("subject", "course", "title", "description", "notes"))
    page_obj = _page(request, queryset)
    homework_done = page_obj.paginator.count == 0
    context = {
        "homeworks": page_obj,
        "page_obj": page_obj,
        "homework_done": homework_done,
        "form": form,
        "query": query,
        "archived": archived,
    }
    return render(request, "dashboard/homework.html", context)


@login_required
@require_POST
def upload_homework_attachment(request, pk):
    homework_item = get_object_or_404(HomeWork, pk=pk, user=request.user)
    return_url = f"{reverse('homework')}?archived=1" if homework_item.is_archived else reverse("homework")
    form = HomeworkAttachmentForm(request.POST, request.FILES)
    if not form.is_valid():
        for error in form.errors.get("file", []):
            messages.error(request, str(error))
        return redirect(return_url)
    upload = form.cleaned_data["file"]
    original_name = "".join(
        character if character >= " " and character not in "\x7f\\/" else "_"
        for character in Path(upload.name).name
    )[:255] or "attachment"
    HomeworkAttachment.objects.create(
        homework=homework_item,
        file=upload,
        original_name=original_name,
        content_type=form.cleaned_data["content_type"],
        size=upload.size,
    )
    messages.success(request, "Attachment added to this assignment.")
    return redirect(return_url)


@login_required
@require_GET
def download_homework_attachment(request, pk):
    attachment = get_object_or_404(
        HomeworkAttachment.objects.select_related("homework"),
        pk=pk,
        homework__user=request.user,
    )
    safe_name = "".join(
        character if character >= " " and character not in "\x7f\\/" else "_"
        for character in Path(attachment.original_name).name
    )[:255] or "attachment"
    response = FileResponse(
        attachment.file.open("rb"),
        as_attachment=True,
        filename=safe_name,
        content_type=attachment.content_type,
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Referrer-Policy"] = "no-referrer"
    return response


@login_required
@require_POST
def delete_homework_attachment(request, pk):
    attachment = get_object_or_404(
        HomeworkAttachment.objects.select_related("homework"),
        pk=pk,
        homework__user=request.user,
    )
    return_url = f"{reverse('homework')}?archived=1" if attachment.homework.is_archived else reverse("homework")
    attachment.delete()
    messages.success(request, "Assignment attachment removed.")
    return redirect(return_url)


@login_required
@require_http_methods(["GET", "POST"])
def homework_steps(request, pk):
    homework_item = get_object_or_404(HomeWork, pk=pk, user=request.user)
    if request.method == "POST":
        form = HomeworkStepForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                locked_homework = HomeWork.objects.select_for_update().get(
                    pk=homework_item.pk, user=request.user
                )
                last_position = locked_homework.steps.aggregate(
                    last=Max("position")
                )["last"]
                step = form.save(commit=False)
                step.homework = locked_homework
                step.position = (
                    last_position if last_position is not None else -1
                ) + 1
                step.save()
            messages.success(request, "Requirement added.")
            return redirect("homework-steps", pk=homework_item.pk)
    else:
        form = HomeworkStepForm()
    return render(request, "dashboard/homework_steps.html", {
        "homework": homework_item,
        "steps": homework_item.steps.select_related("generated_todo"),
        "form": form,
    })


@login_required
@require_POST
def convert_homework_step(request, pk):
    step = get_object_or_404(
        HomeworkStep.objects.select_related("homework", "generated_todo"),
        pk=pk,
        homework__user=request.user,
    )
    with transaction.atomic():
        step = HomeworkStep.objects.select_for_update().select_related(
            "homework", "generated_todo"
        ).get(pk=step.pk, homework__user=request.user)
        if step.generated_todo_id is None:
            task = Todo.objects.create(
                user=request.user,
                title=step.title,
                description=f"From homework: {step.homework.title}",
                category=step.homework.course or step.homework.subject,
                due=step.homework.due,
                priority=step.homework.priority,
                estimated_minutes=step.homework.estimated_minutes,
                mastery_rating=step.homework.mastery_rating,
            )
            step.generated_todo = task
            step.save(update_fields=["generated_todo"])
    messages.success(request, "Requirement is available in your task list.")
    return redirect("todo")


@login_required
@require_POST
def update_homework(request, pk=None):
    with transaction.atomic():
        homework = get_object_or_404(
            HomeWork.objects.select_for_update(), id=pk, user=request.user
        )
        is_finished = _requested_completion_state(request, homework)
        if is_finished is None:
            return HttpResponseBadRequest("is_finished must be 0 or 1.")
        homework.is_finished = is_finished
        homework.save(update_fields=["is_finished"])
        if is_finished:
            _ensure_homework_successor(homework)
    return redirect("homework")


def _ensure_homework_successor(homework):
    if homework.recurrence == "none" or homework.due is None:
        return None
    successor, _created = HomeWork.objects.get_or_create(
        recurrence_source=homework,
        defaults={
            "user": homework.user,
            "subject": homework.subject,
            "course": homework.course,
            "title": homework.title,
            "description": homework.description,
            "due": next_due_datetime(homework.due, homework.recurrence),
            "priority": homework.priority,
            "estimated_minutes": homework.estimated_minutes,
            "mastery_rating": homework.mastery_rating,
            "notes": homework.notes,
            "recurrence": homework.recurrence,
        },
    )
    return successor


@login_required
@require_POST
def archive_homework(request, pk):
    homework = get_object_or_404(HomeWork, pk=pk, user=request.user)
    homework.is_archived = not homework.is_archived
    homework.save(update_fields=["is_archived"])
    return redirect("homework")


@login_required
@require_POST
def bulk_homework(request):
    action = request.POST.get("action")
    raw_ids = request.POST.getlist("homework_ids")
    allowed = {"archive", "restore", "complete", "reopen"}
    if action not in allowed:
        return HttpResponseBadRequest("Choose a supported homework action.")
    if request.POST.get("confirm") != "yes":
        return HttpResponseBadRequest("Confirm the bulk action before submitting.")
    if not raw_ids or len(raw_ids) > 100:
        return HttpResponseBadRequest("Select between 1 and 100 assignments.")
    if any(not value.isdecimal() or int(value) <= 0 for value in raw_ids):
        return HttpResponseBadRequest("Assignment identifiers must be positive integers.")
    ids = {int(value) for value in raw_ids}
    owned = HomeWork.objects.filter(user=request.user, pk__in=ids)
    with transaction.atomic():
        if action in {"archive", "restore"}:
            owned.update(is_archived=(action == "archive"))
        elif action == "complete":
            for homework in owned.select_for_update().order_by("pk"):
                if not homework.is_finished:
                    homework.is_finished = True
                    homework.save(update_fields=["is_finished"])
                _ensure_homework_successor(homework)
        else:
            owned.update(is_finished=False)
    messages.success(request, "Selected assignments updated.")
    return redirect("homework")


@login_required
@require_POST
def delete_homework(request, pk=None):
    homework_item = get_object_or_404(HomeWork, id=pk, user=request.user)
    homework_item.delete()
    return redirect("homework")


@login_required
@require_http_methods(["GET", "POST"])
def edit_homework(request, pk):
    if request.method == "POST":
        with transaction.atomic():
            homework = get_object_or_404(
                HomeWork.objects.select_for_update(), id=pk, user=request.user
            )
            was_finished = homework.is_finished
            form = HomeWorkForm(request.POST, instance=homework)
            if form.is_valid():
                homework = form.save()
                if homework.is_finished and (not was_finished or homework.recurrence != "none"):
                    _ensure_homework_successor(homework)
                messages.success(request, "Homework updated successfully")
                return redirect("homework")
    else:
        homework = get_object_or_404(HomeWork, id=pk, user=request.user)
        form = HomeWorkForm(instance=homework)
    return render(request, "dashboard/task_edit.html", {
        "form": form,
        "item": homework,
        "item_type": "homework",
        "cancel_url": "homework",
    })


@login_required
def youtube(request):
    if request.method == "POST":
        form = DashboardForm(request.POST)
        if form.is_valid():
            text = form.cleaned_data.get("text", "")
            results = search_youtube(text, limit=10)
            context = {"form": form, "results": results}
            return render(request, "dashboard/youtube.html", context)
        messages.error(request, "Please enter a search term.")
    else:
        form = DashboardForm()

    context = {"form": form}
    return render(request, "dashboard/youtube.html", context)


@login_required
def todo(request):
    if request.method == "POST":
        form = ToDoForm(request.POST)
        if form.is_valid():
            todo = form.save(commit=False)
            todo.user = request.user
            last_position = Todo.objects.filter(user=request.user).aggregate(last=Max("position"))["last"]
            todo.position = (last_position if last_position is not None else -10) + 10
            todo.save()
            messages.success(request, "Todo added successfully")
            return redirect("todo")
        else:
            messages.error(request, "Please correct the errors below.")
    else:
        form = ToDoForm()

    query = request.GET.get("q", "")[:200]
    show_archived = request.GET.get("archived") == "1"
    queryset = Todo.objects.filter(
        user=request.user, is_archived=show_archived
    ).prefetch_related("subtasks", "dependencies").order_by("pk")
    status = request.GET.get("status", "all")
    if status not in {"all", "open", "completed", "overdue"}:
        status = "all"
    if status == "open":
        queryset = queryset.filter(is_finished=False)
    elif status == "completed":
        queryset = queryset.filter(is_finished=True)
    elif status == "overdue":
        queryset = queryset.filter(is_finished=False, due__lt=timezone.now())

    priority = request.GET.get("priority", "")
    if priority not in {"1", "2", "3", "4"}:
        priority = ""
    if priority:
        queryset = queryset.filter(priority=int(priority))

    sort = request.GET.get("sort", "custom")
    if sort not in {"created", "custom", "due", "priority", "title"}:
        sort = "custom"
    ordering = {
        "created": ("pk",),
        "custom": ("position", "pk"),
        "due": (F("due").asc(nulls_last=True), "pk"),
        "priority": ("-priority", F("due").asc(nulls_last=True), "pk"),
        "title": (Lower("title"), "pk"),
    }
    queryset = queryset.order_by(*ordering[sort])
    queryset = filter_all_tokens(
        queryset, query, ("title", "description", "category", "tags")
    )
    board_mode = request.GET.get("view") == "board" and not show_archived
    board_columns = None
    if board_mode:
        items = list(queryset.select_related().prefetch_related("subtasks")[:200])
        board_columns = {
            "todo": [item for item in items if item.status == "todo"],
            "in_progress": [item for item in items if item.status == "in_progress"],
            "blocked": [item for item in items if item.status == "blocked"],
            "done": [item for item in items if item.status == "done"],
        }
    page_obj = _page(request, queryset)
    todos_done = page_obj.paginator.count == 0
    next_task = None if show_archived else next_task_for(request.user)
    context = {
        "form": form,
        "todos": page_obj,
        "page_obj": page_obj,
        "todos_done": todos_done,
        "query": query,
        "show_archived": show_archived,
        "status_filter": status,
        "priority_filter": priority,
        "sort": sort,
        "board_mode": board_mode,
        "board_columns": board_columns,
        "board_column_list": ([
            {"key": "todo", "label": "To do", "tasks": board_columns["todo"]},
            {"key": "in_progress", "label": "In progress", "tasks": board_columns["in_progress"]},
            {"key": "blocked", "label": "Blocked", "tasks": board_columns["blocked"]},
            {"key": "done", "label": "Done", "tasks": board_columns["done"]},
        ] if board_columns is not None else []),
        "next_task": next_task,
        "next_task_reason": (
            task_suggestion_reason(next_task) if next_task else ""
        ),
    }
    return render(request, "dashboard/todo.html", context)


@login_required
def todo_calendar(request):
    calendar_mode = request.GET.get("view", "month")
    if calendar_mode not in {"month", "week", "day"}:
        calendar_mode = "month"
    today = timezone.localdate()
    try:
        selected_date = date.fromisoformat(request.GET.get("date", ""))
        if selected_date.year < 1900 or selected_date.year > 9998:
            raise ValueError
    except (TypeError, ValueError):
        selected_date = today
    raw_month = request.GET.get("month", "")
    try:
        first_day = date.fromisoformat(f"{raw_month}-01")
        if (
            first_day.strftime("%Y-%m") != raw_month
            or first_day.year < 1900
            or first_day.year > 9998
        ):
            raise ValueError
    except (TypeError, ValueError):
        first_day = today.replace(day=1)

    if calendar_mode == "day":
        range_start_day = selected_date
        range_end_day = selected_date + timedelta(days=1)
    elif calendar_mode == "week":
        range_start_day = selected_date - timedelta(days=selected_date.weekday())
        range_end_day = range_start_day + timedelta(days=7)
    else:
        range_start_day = first_day
        range_end_day = date(first_day.year + 1, 1, 1) if first_day.month == 12 else date(first_day.year, first_day.month + 1, 1)
    start = timezone.make_aware(datetime.combine(range_start_day, time.min))
    end = timezone.make_aware(datetime.combine(range_end_day, time.min))
    task_by_day = {}
    due_tasks = Todo.objects.filter(
        user=request.user,
        is_archived=False,
        due__gte=start,
        due__lt=end,
    ).order_by("due", "-priority", "pk")
    for task in due_tasks:
        local_date = timezone.localtime(task.due).date()
        task_by_day.setdefault(local_date, []).append(task)
    homework_by_day = {}
    due_homework = HomeWork.objects.filter(
        user=request.user,
        is_archived=False,
        due__gte=start,
        due__lt=end,
    ).order_by("due", "-priority", "pk")
    for assignment in due_homework:
        local_date = timezone.localtime(assignment.due).date()
        homework_by_day.setdefault(local_date, []).append(assignment)
    event_by_day = {}
    events = CalendarEvent.objects.filter(user=request.user, starts_at__lt=end).filter(
        Q(recurrence__in=["weekly", "monthly"]) | Q(recurrence="none", ends_at__gt=start)
    ).order_by("starts_at", "pk")
    for base_event in events:
        for _event, occurrence_start, occurrence_end in event_occurrences(base_event, start, end):
            displayed_event = copy.copy(base_event)
            displayed_event.starts_at = occurrence_start
            displayed_event.ends_at = occurrence_end
            event_start = max(timezone.localtime(occurrence_start).date(), range_start_day)
            event_end = min(timezone.localtime(occurrence_end - timedelta(microseconds=1)).date(), range_end_day - timedelta(days=1))
            event_day = event_start
            while event_day <= event_end:
                event_by_day.setdefault(event_day, []).append(displayed_event)
                event_day += timedelta(days=1)

    if calendar_mode == "month":
        visible_dates = [day for week in month_calendar.Calendar(firstweekday=0).monthdatescalendar(first_day.year, first_day.month) for day in week]
    else:
        visible_dates = [range_start_day + timedelta(days=offset) for offset in range((range_end_day - range_start_day).days)]
    days = [{"date": day, "in_month": day.month == first_day.month,
             "tasks": task_by_day.get(day, []),
             "homework": homework_by_day.get(day, []),
             "events": event_by_day.get(day, [])}
            for day in visible_dates]
    days_by_date = {item["date"]: item for item in days}
    weeks = [[days_by_date[day] for day in week]
             for week in month_calendar.Calendar(firstweekday=0).monthdatescalendar(first_day.year, first_day.month)] if calendar_mode == "month" else []
    previous_month = first_day - timedelta(days=1)
    if calendar_mode == "month":
        previous_href = f"?view=month&month={previous_month.strftime('%Y-%m')}"
        next_href = f"?view=month&month={range_end_day.strftime('%Y-%m')}"
        heading = first_day.strftime("%B %Y")
    else:
        delta = timedelta(days=1 if calendar_mode == "day" else 7)
        previous_href = f"?view={calendar_mode}&date={(range_start_day - delta).isoformat()}"
        next_href = f"?view={calendar_mode}&date={(range_start_day + delta).isoformat()}"
        heading = range_start_day.strftime("%A, %B %d, %Y") if calendar_mode == "day" else f"{range_start_day:%b %d} – {(range_end_day - timedelta(days=1)):%b %d, %Y}"
    context = {
        "month_title": heading,
        "calendar_mode": calendar_mode,
        "view_date": (first_day if calendar_mode == "month" else range_start_day).isoformat(),
        "month_key": first_day.strftime("%Y-%m"),
        "days": days,
        "weeks": weeks,
        "previous_href": previous_href,
        "next_href": next_href,
        "event_form": CalendarEventForm(user=request.user),
        "calendar_events": events,
    }
    return render(request, "dashboard/todo_calendar.html", context)


@login_required
@require_POST
def calendar_event_create(request):
    form = CalendarEventForm(request.POST, user=request.user)
    if form.is_valid():
        event = form.save(commit=False)
        event.user = request.user
        event.save()
        return redirect(f"{reverse('todo-calendar')}?month={timezone.localtime(event.starts_at).strftime('%Y-%m')}")
    messages.error(request, "Please correct the event details.")
    return render(request, "dashboard/calendar_events.html", {"form": form})


@login_required
@require_http_methods(["GET", "POST"])
def calendar_event_edit(request, pk):
    event = get_object_or_404(CalendarEvent, pk=pk, user=request.user)
    if request.method == "POST":
        form = CalendarEventForm(request.POST, user=request.user, instance=event)
        if form.is_valid():
            saved = form.save()
            return redirect(f"{reverse('todo-calendar')}?month={timezone.localtime(saved.starts_at).strftime('%Y-%m')}")
    else:
        form = CalendarEventForm(user=request.user, instance=event)
    return render(request, "dashboard/calendar_events.html", {"form": form, "event": event})


@login_required
@require_POST
def calendar_event_reschedule(request, pk):
    event = get_object_or_404(CalendarEvent, pk=pk, user=request.user)
    form = CalendarEventRescheduleForm(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest("Choose a valid calendar date to move this event.")
    target_date = form.cleaned_data["date"]
    try:
        reschedule_event_series(event, target_date)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    messages.success(request, "The event and its full recurring series were moved.")
    return redirect(f"{reverse('todo-calendar')}?month={target_date:%Y-%m}")


@login_required
@require_POST
def calendar_event_delete(request, pk):
    event = get_object_or_404(CalendarEvent, pk=pk, user=request.user)
    event.delete()
    messages.success(request, "Calendar event deleted.")
    return redirect("todo-calendar")


@login_required
@require_http_methods(["GET", "POST"])
def calendar_import(request):
    form = CalendarImportForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        uploaded_file = form.cleaned_data["calendar_file"]
        try:
            events = parse_ics_events(
                uploaded_file.read(MAX_ICS_BYTES + 1), timezone.get_current_timezone()
            )
        except ValueError as exc:
            form.add_error("calendar_file", str(exc))
        else:
            with transaction.atomic():
                CalendarEvent.objects.bulk_create([
                    CalendarEvent(user=request.user, **event_data) for event_data in events
                ])
            first_month = timezone.localtime(events[0]["starts_at"]).strftime("%Y-%m")
            messages.success(request, f"Imported {len(events)} calendar event(s).")
            return redirect(f"{reverse('todo-calendar')}?month={first_month}")
    return render(request, "dashboard/calendar_import.html", {"form": form})


@login_required
def calendar_export(request):
    events = CalendarEvent.objects.filter(user=request.user).order_by("starts_at", "pk")
    if events.count() > MAX_ICS_EXPORT_EVENTS:
        return HttpResponse("Calendar exports are limited to 5,000 events.", status=413)

    content_lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0",
        "PRODID:-//EduToolsHub//Academic Calendar//EN",
    ]
    content_size = sum(len(line.encode("utf-8")) + 2 for line in content_lines)
    for event in events.iterator(chunk_size=250):
        if len(event.description.encode("utf-8")) > MAX_ICS_EXPORT_BYTES // 2:
            return HttpResponse("An event description is too large to export.", status=413)
        if event.is_all_day:
            start = timezone.localtime(event.starts_at).strftime("%Y%m%d")
            end = timezone.localtime(event.ends_at).strftime("%Y%m%d")
            start_line, end_line = f"DTSTART;VALUE=DATE:{start}", f"DTEND;VALUE=DATE:{end}"
        else:
            start = timezone.localtime(event.starts_at).astimezone(datetime_timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            end = timezone.localtime(event.ends_at).astimezone(datetime_timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            start_line, end_line = f"DTSTART:{start}", f"DTEND:{end}"
        event_lines = [
            "BEGIN:VEVENT", f"UID:event-{event.pk}@edutoolshub",
            f"DTSTAMP:{timezone.now().astimezone(datetime_timezone.utc).strftime('%Y%m%dT%H%M%SZ')}",
            start_line, end_line, f"SUMMARY:{_escape_ical_text(event.title)}",
            f"DESCRIPTION:{_escape_ical_text(event.description)}", f"CATEGORIES:{_escape_ical_text(event.category)}",
        ]
        if event.recurrence in {"weekly", "monthly"}:
            event_lines.append(f"RRULE:FREQ={event.recurrence.upper()}")
        event_lines.append("END:VEVENT")
        folded_lines = [_fold_ical_line(line) for line in event_lines]
        event_size = sum(len(line.encode("utf-8")) + 2 for line in folded_lines)
        if content_size + event_size + len("END:VCALENDAR\r\n") > MAX_ICS_EXPORT_BYTES:
            return HttpResponse("Calendar export exceeds the 5 MB limit.", status=413)
        content_lines.extend(folded_lines)
        content_size += event_size

    content_lines.append("END:VCALENDAR\r\n")
    response = HttpResponse("\r\n".join(content_lines), content_type="text/calendar; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="edutoolshub-calendar.ics"'
    response["Cache-Control"] = "no-store"
    return response


def _escape_ical_text(value):
    normalized = str(value).replace("\r\n", "\n").replace("\r", "\n")
    normalized = "".join(
        character for character in normalized
        if character in "\n\t" or ord(character) >= 32
    )
    return normalized.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold_ical_line(line):
    chunks = []
    current = ""
    current_bytes = 0
    for character in line:
        character_bytes = len(character.encode("utf-8"))
        if current_bytes + character_bytes > 75:
            chunks.append(current)
            current = " "
            current_bytes = 1
        current += character
        current_bytes += character_bytes
    chunks.append(current)
    return "\r\n".join(chunks)


@login_required
@require_POST
def update_todo(request, pk=None):
    requested_state = request.POST.get("is_finished")
    if requested_state is not None and requested_state not in {"0", "1"}:
        return HttpResponseBadRequest("is_finished must be 0 or 1.")
    with transaction.atomic():
        todo = get_object_or_404(
            Todo.objects.select_for_update(), pk=pk, user=request.user
        )
        is_finished = _requested_completion_state(request, todo)
        if is_finished is None:
            return HttpResponseBadRequest("is_finished must be 0 or 1.")
        if is_finished and todo.dependencies.filter(
            prerequisite__is_finished=False
        ).exists():
            messages.error(request, "Complete this task's prerequisites first.")
            return redirect("todo")
        todo.is_finished = is_finished
        todo.status = "done" if is_finished else "todo"
        todo.save(update_fields=["is_finished", "status"])
        if is_finished and todo.recurrence != "none":
            last_position = Todo.objects.filter(user=request.user).aggregate(last=Max("position"))["last"]
            Todo.objects.get_or_create(
                recurrence_source=todo,
                defaults={
                    "user": todo.user,
                    "title": todo.title,
                    "description": todo.description,
                    "category": todo.category,
                    "tags": todo.tags,
                    "due": next_due_datetime(todo.due, todo.recurrence),
                    "recurrence": todo.recurrence,
                    "priority": todo.priority,
                    "estimated_minutes": todo.estimated_minutes,
                    "mastery_rating": todo.mastery_rating,
                    "position": (last_position if last_position is not None else -10) + 10,
                },
            )
    return redirect("todo")


@login_required
@require_POST
def update_todo_status(request, pk):
    status = request.POST.get("status")
    if status not in {choice[0] for choice in Todo.STATUS_CHOICES}:
        return HttpResponseBadRequest("Invalid task status.")
    with transaction.atomic():
        task = get_object_or_404(Todo.objects.select_for_update(), pk=pk, user=request.user)
        if status == "done" and task.dependencies.filter(prerequisite__is_finished=False).exists():
            messages.error(request, "Complete this task's prerequisites first.")
            return redirect("todo")
        task.status = status
        task.is_finished = status == "done"
        task.save(update_fields=["status", "is_finished"])
    messages.success(request, "Task status updated.")
    return redirect("todo")


@login_required
@require_POST
def archive_todo(request, pk):
    todo_item = get_object_or_404(Todo, pk=pk, user=request.user)
    action = request.POST.get("action")
    if action not in {"archive", "restore"}:
        return HttpResponseBadRequest("action must be archive or restore.")
    todo_item.is_archived = action == "archive"
    todo_item.save(update_fields=["is_archived"])
    messages.success(
        request,
        "Task archived." if todo_item.is_archived else "Task restored.",
    )
    return redirect("todo")


@login_required
@require_POST
def move_todo(request, pk):
    direction = request.POST.get("direction")
    if direction not in {"up", "down"}:
        return HttpResponseBadRequest("direction must be up or down.")
    with transaction.atomic():
        task = get_object_or_404(Todo.objects.select_for_update(), pk=pk, user=request.user)
        siblings = list(Todo.objects.select_for_update().filter(
            user=request.user, is_archived=task.is_archived
        ).order_by("position", "pk"))
        for index, item in enumerate(siblings):
            item.position = index * 10
        index = next(index for index, item in enumerate(siblings) if item.pk == task.pk)
        neighbor_index = index - 1 if direction == "up" else index + 1
        if 0 <= neighbor_index < len(siblings):
            siblings[index].position, siblings[neighbor_index].position = (
                siblings[neighbor_index].position, siblings[index].position
            )
        Todo.objects.bulk_update(siblings, ["position"])
    return redirect("todo")


@login_required
@require_POST
def reorder_todo(request, pk):
    target_id = request.POST.get("target_id", "")
    placement = request.POST.get("placement", "")
    if not target_id.isdecimal() or int(target_id) <= 0:
        return HttpResponseBadRequest("target_id must be a positive task identifier.")
    if placement not in {"before", "after"}:
        return HttpResponseBadRequest("placement must be before or after.")
    target_id = int(target_id)

    with transaction.atomic():
        task = get_object_or_404(Todo.objects.select_for_update(), pk=pk, user=request.user)
        target = get_object_or_404(
            Todo.objects.select_for_update(),
            pk=target_id, user=request.user, is_archived=task.is_archived,
        )
        if task.pk != target.pk:
            siblings = list(Todo.objects.select_for_update().filter(
                user=request.user, is_archived=task.is_archived,
            ).order_by("position", "pk"))
            siblings.remove(task)
            target_index = next(index for index, item in enumerate(siblings) if item.pk == target.pk)
            insert_at = target_index if placement == "before" else target_index + 1
            siblings.insert(insert_at, task)
            for index, item in enumerate(siblings):
                item.position = index * 10
            Todo.objects.bulk_update(siblings, ["position"])
    return HttpResponse(status=204)


@login_required
@require_POST
def bulk_todo(request):
    raw_ids = request.POST.getlist("todo_ids")
    action = request.POST.get("action")
    if action not in {"archive", "restore"}:
        return HttpResponseBadRequest("action must be archive or restore.")
    if not raw_ids or len(raw_ids) > 100:
        return HttpResponseBadRequest("Select between 1 and 100 tasks.")
    if any(not value.isdecimal() or int(value) <= 0 for value in raw_ids):
        return HttpResponseBadRequest("Task identifiers must be positive integers.")

    task_ids = {int(value) for value in raw_ids}
    with transaction.atomic():
        Todo.objects.filter(user=request.user, pk__in=task_ids).update(
            is_archived=(action == "archive")
        )
    messages.success(request, "Selected tasks updated.")
    return redirect("todo")


@login_required
@require_http_methods(["GET", "POST"])
def todo_subtasks(request, pk):
    todo_item = get_object_or_404(Todo, pk=pk, user=request.user)
    if request.method == "POST":
        form = TodoSubtaskForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                locked_todo = Todo.objects.select_for_update().get(
                    pk=todo_item.pk, user=request.user
                )
                last_position = locked_todo.subtasks.aggregate(
                    last=Max("position")
                )["last"]
                subtask = form.save(commit=False)
                subtask.todo = locked_todo
                subtask.position = (
                    last_position if last_position is not None else -1
                ) + 1
                subtask.save()
            messages.success(request, "Subtask added.")
            return redirect("todo-subtasks", pk=todo_item.pk)
    else:
        form = TodoSubtaskForm()
    return render(request, "dashboard/todo_subtasks.html", {
        "todo": todo_item,
        "subtasks": todo_item.subtasks.all(),
        "form": form,
    })


@login_required
@require_http_methods(["GET", "POST"])
def todo_dependencies(request, pk):
    todo_item = get_object_or_404(Todo, pk=pk, user=request.user)
    if request.method == "POST":
        form = TodoDependencyForm(
            request.POST, user=request.user, task=todo_item
        )
        if form.is_valid():
            saved, message = create_task_dependency(
                request.user,
                todo_item.pk,
                form.cleaned_data["prerequisite"].pk,
            )
            if saved:
                messages.success(request, message)
                return redirect("todo-dependencies", pk=todo_item.pk)
            form.add_error(None, message)
    else:
        form = TodoDependencyForm(user=request.user, task=todo_item)
    return render(request, "dashboard/todo_dependencies.html", {
        "todo": todo_item,
        "dependencies": todo_item.dependencies.select_related("prerequisite"),
        "form": form,
    })


@login_required
@require_POST
def delete_todo_dependency(request, pk):
    dependency = get_object_or_404(
        TodoDependency.objects.select_related("todo"),
        pk=pk,
        todo__user=request.user,
    )
    todo_id = dependency.todo_id
    dependency.delete()
    messages.success(request, "Prerequisite removed.")
    return redirect("todo-dependencies", pk=todo_id)


@login_required
@require_POST
def complete_todo_subtask(request, pk):
    subtask = get_object_or_404(
        TodoSubtask.objects.select_related("todo"),
        pk=pk,
        todo__user=request.user,
    )
    value = request.POST.get("is_finished")
    if value not in {"0", "1"}:
        return HttpResponseBadRequest("is_finished must be 0 or 1.")
    subtask.is_finished = value == "1"
    subtask.save(update_fields=["is_finished"])
    return redirect("todo-subtasks", pk=subtask.todo_id)


@login_required
@require_POST
def delete_todo(request, pk=None):
    todo = get_object_or_404(Todo, id=pk, user=request.user)
    todo.delete()
    return redirect("todo")


@login_required
@require_http_methods(["GET", "POST"])
def edit_todo(request, pk):
    todo_item = get_object_or_404(Todo, id=pk, user=request.user)
    if request.method == "POST":
        form = ToDoForm(request.POST, instance=todo_item)
        if form.is_valid():
            form.save()
            messages.success(request, "Todo updated successfully")
            return redirect("todo")
    else:
        form = ToDoForm(instance=todo_item)
    return render(request, "dashboard/task_edit.html", {
        "form": form,
        "item": todo_item,
        "item_type": "todo",
        "cancel_url": "todo",
    })


@login_required
def books(request):
    if request.method == "POST":
        form = DashboardForm(request.POST)
        if form.is_valid():
            text = form.cleaned_data.get("text", "")
            results = search_books(text, limit=10)
            context = {"form": form, "results": results}
            return render(request, "dashboard/books.html", context)
        messages.error(request, "Please enter a search term.")
    else:
        form = DashboardForm()

    context = {"form": form}
    return render(request, "dashboard/books.html", context)


@login_required
def dictionary(request):
    if request.method == "POST":
        form = DashboardForm(request.POST)
        if form.is_valid():
            text = form.cleaned_data.get("text", "")
            details = lookup_dictionary(text)
            if details:
                context = {"form": form, "input": text, **details}
            else:
                context = {"form": form, "input": ""}
            return render(request, "dashboard/dictionary.html", context)
        messages.error(request, "Please enter a search term.")
    else:
        form = DashboardForm()
        context = {"form": form}
    return render(request, "dashboard/dictionary.html", context)


@login_required
def wiki(request):
    if request.method == "POST":
        form = DashboardForm(request.POST)
        if form.is_valid():
            text = form.cleaned_data.get("text", "")
            # use full text for lookup; lookup_wikipedia will sanitize/shorten
            context = {"form": form, **lookup_wikipedia(text)}
            return render(request, "dashboard/wiki.html", context)
        messages.error(request, "Please enter a search term.")
    else:
        form = DashboardForm()
        context = {"form": form}
    return render(request, "dashboard/wiki.html", context)


@login_required
def resource_search(request):
    provider_choices = [
        ("wikipedia", "Wikipedia"),
        ("dictionary", "Dictionary"),
        ("books", "Google Books"),
        ("youtube", "YouTube"),
    ]
    query = request.GET.get("q", "").strip()
    requested = request.GET.getlist("provider")
    providers = requested if requested else [name for name, _ in provider_choices]
    providers = [name for name in providers if name in dict(provider_choices)]
    results = []
    error = ""
    if len(query) > 200:
        error = "Search terms must be 200 characters or fewer."
    elif query and providers:
        results = search_all_resources(query, providers=providers)
    saved_urls = set(SavedResource.objects.filter(user=request.user).values_list("url", flat=True))
    return render(request, "dashboard/resource_search.html", {
        "query": query,
        "provider_choices": provider_choices,
        "selected_providers": providers,
        "results": results,
        "search_error": error,
        "saved_urls": saved_urls,
    })


@login_required
def saved_resources(request):
    collection = request.GET.get("collection", "")[:80].strip()
    resources = SavedResource.objects.filter(user=request.user)
    favorites_only = request.GET.get("favorites") == "1"
    if favorites_only:
        resources = resources.filter(is_favorite=True)
    if collection:
        resources = resources.filter(collection__iexact=collection)
    collections = SavedResource.objects.filter(user=request.user).exclude(
        collection=""
    ).order_by("collection").values_list("collection", flat=True).distinct()
    resource_list = list(resources[:100])
    related_resources = {}
    for resource in resource_list:
        same_collection = [
            candidate for candidate in resource_list
            if candidate.pk != resource.pk and resource.collection
            and candidate.collection.casefold() == resource.collection.casefold()
        ][:3]
        suggestions = [
            {"resource": candidate, "reason": "Same collection"}
            for candidate in same_collection
        ]
        if len(suggestions) < 3:
            same_provider = [
                candidate for candidate in resource_list
                if candidate.pk != resource.pk and candidate.provider == resource.provider
                and candidate.pk not in {item["resource"].pk for item in suggestions}
            ][:3 - len(suggestions)]
            suggestions.extend(
                {"resource": candidate, "reason": "Same provider"}
                for candidate in same_provider
            )
        related_resources[resource.pk] = suggestions
        resource.related_resources = suggestions
    return render(request, "dashboard/saved_resources.html", {
        "resources": resource_list, "collection": collection, "collections": collections,
        "favorites_only": favorites_only,
        "related_resources": related_resources,
    })


@login_required
@require_POST
def favorite_saved_resource(request, pk):
    resource = get_object_or_404(SavedResource, pk=pk, user=request.user)
    resource.is_favorite = not resource.is_favorite
    resource.save(update_fields=["is_favorite"])
    return redirect("saved-resources")


@login_required
def open_saved_resource(request, pk):
    resource = get_object_or_404(SavedResource, pk=pk, user=request.user)
    if not external_url(resource.url) or urlsplit(resource.url).scheme.lower() != "https":
        return HttpResponseBadRequest("This saved resource URL is no longer allowed.")
    SavedResource.objects.filter(pk=resource.pk, user=request.user).update(
        last_accessed_at=timezone.now()
    )
    response = redirect(resource.url)
    response["Referrer-Policy"] = "no-referrer"
    return response


@login_required
@require_POST
def save_resource(request):
    provider = request.POST.get("provider", "")[:20]
    title = request.POST.get("title", "").strip()[:300]
    url = request.POST.get("url", "").strip()[:1000]
    description = request.POST.get("description", "").strip()[:5000]
    collection = request.POST.get("collection", "").strip()[:80]
    if (
        provider not in dict(SavedResource.PROVIDER_CHOICES)
        or not title
        or not external_url(url)
        or urlsplit(url).scheme.lower() != "https"
    ):
        return HttpResponseBadRequest("Invalid resource details.")
    SavedResource.objects.get_or_create(
        user=request.user, url=url,
        defaults={"provider": provider, "title": title, "description": description, "collection": collection},
    )
    messages.success(request, "Resource saved to your library.")
    return redirect("saved-resources")


@login_required
@require_POST
def delete_saved_resource(request, pk):
    resource = get_object_or_404(SavedResource, pk=pk, user=request.user)
    resource.delete()
    messages.success(request, "Saved resource removed.")
    return redirect("saved-resources")


@login_required
def conversion(request):
    if request.method == "POST":
        form = ConversionForm(request.POST)
        if form.is_valid():
            measurement = form.cleaned_data.get("measurement")
            if measurement == "length":
                measurement_form = ConversationLengthForm(request.POST)
                context = {"form": form, "m_form": measurement_form, "input": True}
                if measurement_form.is_valid():
                    input_value = measurement_form.cleaned_data.get("input")
                    source_unit = measurement_form.cleaned_data.get("measure1")
                    target_unit = measurement_form.cleaned_data.get("measure2")
                    answer = ""
                    if input_value is not None:
                        converted = convert_length(
                            input_value, source_unit, target_unit
                        )
                        answer = converted or ""
                    context["answer"] = answer
            elif measurement == "mass":
                measurement_form = ConversationMassForm(request.POST)
                context = {"form": form, "m_form": measurement_form, "input": True}
                if measurement_form.is_valid():
                    input_value = measurement_form.cleaned_data.get("input")
                    source_unit = measurement_form.cleaned_data.get("measure1")
                    target_unit = measurement_form.cleaned_data.get("measure2")
                    answer = ""
                    if input_value is not None:
                        converted = convert_mass(
                            input_value, source_unit, target_unit
                        )
                        answer = converted or ""
                    context["answer"] = answer
            else:
                context = {"form": form, "input": False}
        else:
            messages.error(request, "Please correct the errors in the form.")
    else:
        form = ConversionForm()
        context = {"form": form, "input": False}
    return render(request, "dashboard/conversion.html", context)


def register(request):
    if request.method == "POST":
        form = UserRegistrationForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            UserPreferences.objects.get_or_create(user=user)
            username = form.cleaned_data.get("username")
            messages.success(request, f"Account Created for {username}")
            return redirect("onboarding")
    else:
        form = UserRegistrationForm()
    context = {"form": form}
    return render(request, "dashboard/register.html", context)


@login_required
@require_http_methods(["GET", "POST"])
def onboarding(request):
    preferences, _created = UserPreferences.objects.get_or_create(user=request.user)
    if preferences.onboarding_complete:
        return redirect("home")
    if request.method == "POST" and request.POST.get("skip") == "1":
        preferences.onboarding_complete = True
        preferences.save(update_fields=["onboarding_complete", "updated_at"])
        messages.info(request, "You can update your study preferences from your profile.")
        return redirect("home")
    if request.method == "POST":
        form = OnboardingForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            for field in (
                "academic_level", "subjects", "preferred_study_start", "preferred_study_end",
                "timezone", "theme", "task_reminders", "homework_reminders", "exam_reminders",
                "calendar_event_reminders", "study_reminders", "daily_summary", "weekly_summary",
                "reminder_minutes",
            ):
                setattr(preferences, field, data[field])
            preferences.onboarding_complete = True
            preferences.save()
            request.session["django_timezone"] = preferences.timezone
            StudyGoal.objects.update_or_create(
                user=request.user,
                defaults={"daily_minutes": data["daily_minutes"], "weekly_minutes": data["weekly_minutes"]},
            )
            messages.success(request, "Your study space is ready.")
            return redirect("home")
    else:
        form = OnboardingForm(initial={
            "academic_level": preferences.academic_level,
            "subjects": preferences.subjects,
            "preferred_study_start": preferences.preferred_study_start,
            "preferred_study_end": preferences.preferred_study_end,
            "timezone": preferences.timezone,
            "theme": preferences.theme,
            "task_reminders": preferences.task_reminders,
            "homework_reminders": preferences.homework_reminders,
            "exam_reminders": preferences.exam_reminders,
            "calendar_event_reminders": preferences.calendar_event_reminders,
            "study_reminders": preferences.study_reminders,
            "daily_summary": preferences.daily_summary,
            "weekly_summary": preferences.weekly_summary,
            "reminder_minutes": preferences.reminder_minutes,
        })
    return render(request, "dashboard/onboarding.html", {"form": form})


@login_required
def profile(request):
    homeworks = HomeWork.objects.filter(is_finished=False, user=request.user)
    todos = Todo.objects.filter(is_finished=False, user=request.user)

    homework_done = not homeworks.exists()
    todos_done = not todos.exists()
    preferences, _created = UserPreferences.objects.get_or_create(user=request.user)
    context = {
        "homeworks": homeworks,
        "todos": todos,
        "homework_done": homework_done,
        "todos_done": todos_done,
        "preferences_form": UserPreferencesForm(instance=preferences),
        "preferences": preferences,
    }

    return render(request, "dashboard/profile.html", context)


@login_required
@require_http_methods(["GET", "POST"])
def update_preferences(request):
    preferences = UserPreferences.objects.filter(user=request.user).first()
    if preferences is None:
        preferences = UserPreferences(user=request.user)
    if request.method == "POST":
        form = UserPreferencesForm(request.POST, instance=preferences)
        if form.is_valid():
            saved = form.save()
            request.session["django_timezone"] = saved.timezone
            messages.success(request, "Preferences updated.")
            return redirect("profile")
    else:
        form = UserPreferencesForm(instance=preferences)
    return render(request, "dashboard/preferences.html", {"form": form})


@login_required
@require_http_methods(["GET", "POST"])
def dashboard_customization(request):
    preferences, _created = UserPreferences.objects.get_or_create(user=request.user)
    if request.method == "POST":
        form = DashboardCustomizationForm(request.POST)
        if form.is_valid():
            preferences.dashboard_sections = form.cleaned_data["visible_sections"]
            preferences.save(update_fields=["dashboard_sections", "updated_at"])
            messages.success(request, "Dashboard layout updated.")
            return redirect("home")
    else:
        form = DashboardCustomizationForm(initial={
            "visible_sections": preferences.dashboard_sections,
        })
    return render(request, "dashboard/dashboard_customization.html", {"form": form})


@login_required
@require_http_methods(["GET", "POST"])
def ai_tutor(request):
    provider_ready = ai_provider_is_configured()
    form = AIQuestionForm(request.POST or None, user=request.user)
    error = ""
    response_status = 200
    if request.method == "POST" and form.is_valid():
        if not provider_ready:
            error = "The AI tutor is not available yet. Please try again later."
            response_status = 503
        elif not consume_ai_request(
            request.user.pk, request.META.get("REMOTE_ADDR", "")
        ):
            error = "The AI tutor is busy. Please wait before submitting another question."
            response_status = 429
        else:
            source_note = form.cleaned_data["context_note"]
            job = AIStudyJob.objects.create(
                user=request.user,
                question=form.cleaned_data["question"].strip(),
                context_note=source_note,
                context_title=source_note.title[:200] if source_note else "",
                context_text=source_note.description[:12000] if source_note else "",
                response_style=form.cleaned_data["response_style"],
            )
            messages.info(
                request,
                "Your question is queued. Refresh its page after the worker processes it.",
            )
            return redirect("ai-tutor-job", pk=job.pk)
    return render(request, "dashboard/ai_tutor.html", {
        "form": form,
        "jobs": AIStudyJob.objects.filter(user=request.user).order_by("-created_at", "-pk")[:10],
        "provider_ready": provider_ready,
        "error": error,
    }, status=response_status)


@login_required
@require_GET
def ai_tutor_job(request, pk):
    job = get_object_or_404(AIStudyJob, user=request.user, pk=pk)
    draft_cards = []
    draft_quiz = None
    draft_quiz_saved = False
    draft_output_valid = True
    if job.status == "complete" and job.response_style == "flashcard_draft":
        try:
            from .ai_services import parse_flashcard_draft_output

            draft_cards = parse_flashcard_draft_output(job.answer)
        except ValueError:
            draft_output_valid = False
        for index, card in enumerate(draft_cards):
            card["index"] = index
            card["approved"] = index in (job.approved_draft_indices or [])
    elif job.status == "complete" and job.response_style == "quiz_draft":
        try:
            from .ai_services import parse_quiz_draft_output

            draft_quiz = parse_quiz_draft_output(job.answer)
            draft_quiz_saved = 0 in (job.approved_draft_indices or [])
        except ValueError:
            draft_output_valid = False
    return render(request, "dashboard/ai_tutor_job.html", {
        "job": job,
        "context_note_available": bool(job.context_note_id and job.context_note.user_id == request.user.pk),
        "draft_cards": draft_cards,
        "draft_quiz": draft_quiz,
        "draft_quiz_saved": draft_quiz_saved,
        "draft_quiz_form": (
            AIQuizApprovalForm(questions=draft_quiz["questions"])
            if draft_quiz and not draft_quiz_saved else None
        ),
        "draft_output_valid": draft_output_valid,
    })


@login_required
@require_POST
def ai_tutor_draft_save(request, pk, draft_index):
    with transaction.atomic():
        job = get_object_or_404(
            AIStudyJob.objects.select_for_update(), user=request.user, pk=pk,
        )
        if job.status != "complete" or job.response_style != "flashcard_draft":
            raise Http404
        from .ai_services import parse_flashcard_draft_output

        try:
            draft_cards = parse_flashcard_draft_output(job.answer)
        except ValueError:
            raise Http404
        if draft_index < 0 or draft_index >= len(draft_cards):
            raise Http404
        approved = list(job.approved_draft_indices or [])
        if draft_index in approved:
            messages.info(request, "This draft card has already been saved.")
            return redirect("ai-tutor-job", pk=job.pk)
        form = AIFlashcardApprovalForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Review the draft fields and explicitly approve the card before saving.")
            return redirect("ai-tutor-job", pk=job.pk)
        source_note = job.context_note
        if source_note and source_note.user_id != request.user.pk:
            source_note = None
        Flashcard.objects.create(
            user=request.user,
            question=form.cleaned_data["question"].strip(),
            answer=form.cleaned_data["answer"].strip(),
            subject=form.cleaned_data["subject"].strip(),
            source_note=source_note,
            generated_by_ai=True,
        )
        approved.append(draft_index)
        job.approved_draft_indices = approved
        job.save(update_fields=["approved_draft_indices"])
    messages.success(request, "Reviewed flashcard saved to your cards.")
    return redirect("ai-tutor-job", pk=job.pk)


@login_required
@require_POST
def ai_tutor_quiz_save(request, pk):
    with transaction.atomic():
        job = get_object_or_404(
            AIStudyJob.objects.select_for_update(), user=request.user, pk=pk,
        )
        if job.status != "complete" or job.response_style != "quiz_draft":
            raise Http404
        from .ai_services import parse_quiz_draft_output

        try:
            draft = parse_quiz_draft_output(job.answer)
        except ValueError:
            raise Http404
        approved = list(job.approved_draft_indices or [])
        if 0 in approved:
            messages.info(request, "This quiz draft has already been saved.")
            return redirect("ai-tutor-job", pk=job.pk)
        form = AIQuizApprovalForm(request.POST, questions=draft["questions"])
        if not form.is_valid():
            messages.error(request, "Review all quiz fields and explicitly approve before saving.")
            return redirect("ai-tutor-job", pk=job.pk)
        source_note = job.context_note
        if source_note and source_note.user_id != request.user.pk:
            source_note = None
        quiz = PracticeQuiz.objects.create(
            user=request.user, title=form.cleaned_data["title"].strip(),
            source_note=source_note,
        )
        for question in form.cleaned_data["questions"]:
            PracticeQuestion.objects.create(
                quiz=quiz, prompt=question["prompt"].strip(),
                question_type="multiple_choice", choices=question["choices"],
                correct_index=question["correct_index"], explanation=question["explanation"],
            )
        approved.append(0)
        job.approved_draft_indices = approved
        job.save(update_fields=["approved_draft_indices"])
    messages.success(request, "Reviewed quiz saved to your practice quizzes.")
    return redirect("ai-tutor-job", pk=job.pk)


@login_required
@require_http_methods(["GET", "POST"])
def account_delete(request):
    if request.method == "POST":
        form = AccountDeletionForm(request.POST)
        if form.is_valid():
            if not request.user.check_password(form.cleaned_data["password"]):
                form.add_error("password", "The password is incorrect.")
            else:
                with transaction.atomic():
                    request.user.delete()
                logout(request)
                messages.success(request, "Your account and associated data were deleted.")
                return redirect("home")
    else:
        form = AccountDeletionForm()
    return render(request, "dashboard/account_delete.html", {"form": form})


@login_required
def notification_list(request):
    return render(request, "dashboard/notifications.html", {
        "notifications": Notification.objects.filter(user=request.user)[:100],
    })


@login_required
@require_POST
def notification_read(request, pk):
    notification = get_object_or_404(Notification, pk=pk, user=request.user)
    if notification.read_at is None:
        notification.read_at = timezone.now()
        notification.save(update_fields=["read_at"])
    return redirect("notifications")


def _export_flashcards(user):
    return [
        {"question": card.question, "answer": card.answer, "subject": card.subject,
         "source_note": card.source_note.title if card.source_note_id else None,
         "due_at": card.due_at.isoformat(), "interval_days": card.interval_days,
         "ease_factor": card.ease_factor, "repetitions": card.repetitions,
         "is_suspended": card.is_suspended, "is_archived": card.is_archived,
         "generated_by_ai": card.generated_by_ai,
         "buried_until": card.buried_until.isoformat() if card.buried_until else None,
         "reviews": [{"rating": review.rating, "reviewed_at": review.reviewed_at.isoformat(),
                      "scheduler_version": review.scheduler_version}
                     for review in card.reviews.all()]}
        for card in Flashcard.objects.filter(user=user).select_related("source_note").prefetch_related("reviews")
    ]


def _export_quizzes(user):
    return [
        {"title": quiz.title, "source_note": quiz.source_note.title if quiz.source_note_id else None,
         "questions": [{"prompt": question.prompt, "question_type": question.question_type,
                        "choices": question.choices, "correct_index": question.correct_index,
                        "correct_indices": question.correct_indices,
                        "distractor_explanations": question.distractor_explanations,
                        "explanation": question.explanation}
                       for question in quiz.questions.all()],
         "attempts": [{"score": attempt.score, "question_count": attempt.question_count,
                       "submitted_at": attempt.submitted_at.isoformat()}
                      for attempt in quiz.attempts.filter(user=user)]}
        for quiz in PracticeQuiz.objects.filter(user=user).select_related("source_note").prefetch_related("questions", "attempts")
    ]


def _export_notes(notes):
    return [
        {
            "title": note.title,
            "description": note.description,
            "category": note.category,
            "tags": note.tags,
            "is_pinned": note.is_pinned,
            "is_favorite": note.is_favorite,
            "folder": note.folder.name if note.folder_id else None,
            "is_archived": note.is_archived,
            "linked_notes": [link.target.title for link in note.outgoing_links.all()],
            "revisions": [
                {"title": revision.title, "description": revision.description,
                 "category": revision.category, "tags": revision.tags,
                 "folder": revision.folder_name, "created_at": revision.created_at.isoformat()}
                for revision in note.revisions.all()
            ],
            "updated_at": note.updated_at.isoformat(),
            "attachments": [
                {
                    "original_name": attachment.original_name,
                    "content_type": attachment.content_type,
                    "size": attachment.size,
                    "created_at": attachment.created_at.isoformat(),
                }
                for attachment in note.attachments.all()
            ],
        }
        for note in notes
    ]


def _export_homework(homeworks):
    return [
        {
            "subject": homework_item.subject,
            "course": homework_item.course,
            "title": homework_item.title,
            "description": homework_item.description,
            "notes": homework_item.notes,
            "due": homework_item.due.isoformat(),
            "recurrence": homework_item.recurrence,
            "priority": homework_item.priority,
            "estimated_minutes": homework_item.estimated_minutes,
            "mastery_rating": homework_item.mastery_rating,
            "is_finished": homework_item.is_finished,
            "is_archived": homework_item.is_archived,
            "requirements": [
                {"title": step.title, "is_finished": step.is_finished, "position": step.position}
                for step in homework_item.steps.all()
            ],
            "attachments": [
                {
                    "original_name": attachment.original_name,
                    "content_type": attachment.content_type,
                    "size": attachment.size,
                    "created_at": attachment.created_at.isoformat(),
                }
                for attachment in homework_item.attachments.all()
            ],
        }
        for homework_item in homeworks
    ]


def _export_tasks(todos):
    return [
        {
            "title": task.title,
            "description": task.description,
            "notes": task.notes,
            "category": task.category,
            "tags": task.tags,
            "due": task.due.isoformat() if task.due else None,
            "recurrence": task.recurrence,
            "priority": task.priority,
            "estimated_minutes": task.estimated_minutes,
            "mastery_rating": task.mastery_rating,
            "is_finished": task.is_finished,
            "is_archived": task.is_archived,
            "status": task.status,
            "position": task.position,
            "subtasks": [
                {"title": child.title, "is_finished": child.is_finished, "position": child.position}
                for child in task.subtasks.all()
            ],
            "prerequisites": [
                dependency.prerequisite.title
                for dependency in task.dependencies.all()
            ],
        }
        for task in todos
    ]


def _export_study_sessions(user):
    return [
        {
            "subject": session.subject,
            "notes": session.notes,
            "started_at": session.started_at.isoformat(),
            "ended_at": session.ended_at.isoformat() if session.ended_at else None,
            "task": session.task.title if session.task_id else None,
        }
        for session in StudySession.objects.filter(user=user).select_related("task").order_by("pk")
    ]


def _export_saved_resources(user):
    return [
        {
            "provider": resource.provider,
            "title": resource.title,
            "url": resource.url,
            "description": resource.description,
            "collection": resource.collection,
            "is_favorite": resource.is_favorite,
            "created_at": resource.created_at.isoformat(),
            "last_accessed_at": resource.last_accessed_at.isoformat()
            if resource.last_accessed_at else None,
        }
        for resource in SavedResource.objects.filter(user=user).order_by("pk")
    ]


def _export_calendar_events(user):
    return [
        {
            "title": event.title,
            "description": event.description,
            "category": event.category,
            "starts_at": event.starts_at.isoformat(),
            "ends_at": event.ends_at.isoformat(),
            "is_all_day": event.is_all_day,
            "recurrence": event.recurrence,
            "planned_task": event.planned_task.title if event.planned_task_id else None,
            "planned_assignment": event.planned_homework.title if event.planned_homework_id else None,
            "planned_minutes": event.planned_minutes,
        }
        for event in CalendarEvent.objects.filter(user=user)
        .select_related("planned_task", "planned_homework").order_by("pk")
    ]


def _export_study_goal(user):
    return (
        {
            "daily_minutes": user.study_goal.daily_minutes,
            "weekly_minutes": user.study_goal.weekly_minutes,
        }
        if StudyGoal.objects.filter(user=user).exists()
        else None
    )


def _export_notification_preferences(user):
    return (
        {
            "task_reminders": user.preferences.task_reminders,
            "homework_reminders": user.preferences.homework_reminders,
            "exam_reminders": user.preferences.exam_reminders,
            "calendar_event_reminders": user.preferences.calendar_event_reminders,
            "study_reminders": user.preferences.study_reminders,
            "daily_summary": user.preferences.daily_summary,
            "weekly_summary": user.preferences.weekly_summary,
            "reminder_minutes": user.preferences.reminder_minutes,
            "daily_review_target": user.preferences.daily_review_target,
            "daily_new_card_target": user.preferences.daily_new_card_target,
            "flashcard_max_interval_days": user.preferences.flashcard_max_interval_days,
            "flashcard_scheduler": user.preferences.flashcard_scheduler,
            "flashcard_desired_retention": float(user.preferences.flashcard_desired_retention),
            "flashcard_learning_steps": user.preferences.flashcard_learning_steps,
            "flashcard_relearning_steps": user.preferences.flashcard_relearning_steps,
            "timezone": user.preferences.timezone,
            "theme": user.preferences.theme,
            "onboarding_complete": user.preferences.onboarding_complete,
            "academic_level": user.preferences.academic_level,
            "subjects": user.preferences.subjects,
            "preferred_study_start": user.preferences.preferred_study_start.isoformat()
            if user.preferences.preferred_study_start else None,
            "preferred_study_end": user.preferences.preferred_study_end.isoformat()
            if user.preferences.preferred_study_end else None,
        }
        if UserPreferences.objects.filter(user=user).exists()
        else None
    )


def _export_notifications(user):
    return [
        {
            "kind": notification.kind,
            "message": notification.message,
            "scheduled_for": notification.scheduled_for.isoformat(),
            "created_at": notification.created_at.isoformat(),
            "read_at": notification.read_at.isoformat() if notification.read_at else None,
        }
        for notification in Notification.objects.filter(user=user).order_by("pk")
    ]


def _export_ai_tutor_jobs(user):
    return [
        {
            "question": job.question,
            "context_note_title": job.context_title,
            "context_note_text": job.context_text,
            "response_style": job.response_style,
            "answer": job.answer,
            "answer_citations": job.answer_citations,
            "approved_draft_indices": job.approved_draft_indices,
            "status": job.status,
            "created_at": job.created_at.isoformat(),
        }
        for job in AIStudyJob.objects.filter(user=user).order_by("created_at", "pk")
    ]


def _build_account_export_payload(user, notes, homeworks, todos):
    return {
        "schema_version": 2,
        "exported_at": timezone.now().isoformat(),
        "account": {
            "username": user.get_username(),
            "email": user.email,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "date_joined": user.date_joined.isoformat(),
        },
        "records": _export_model_records(user),
        "flashcards": _export_flashcards(user),
        "quizzes": _export_quizzes(user),
        "notes": _export_notes(notes),
        "homework": _export_homework(homeworks),
        "tasks": _export_tasks(todos),
        "study_sessions": _export_study_sessions(user),
        "saved_resources": _export_saved_resources(user),
        "calendar_events": _export_calendar_events(user),
        "study_goal": _export_study_goal(user),
        "notification_preferences": _export_notification_preferences(user),
        "notifications": _export_notifications(user),
        "ai_tutor_jobs": _export_ai_tutor_jobs(user),
    }


@login_required
def data_export(request):
    """Download a JSON archive containing only the signed-in user's records."""
    user = request.user
    notes = Notes.objects.filter(user=user).prefetch_related(
        "outgoing_links__target", "revisions", "attachments"
    ).order_by("pk")
    homeworks = HomeWork.objects.filter(user=user).prefetch_related("steps", "attachments").order_by("pk")
    todos = Todo.objects.filter(user=user).prefetch_related(
        "subtasks", "dependencies__prerequisite"
    ).order_by("pk")
    payload = _build_account_export_payload(user, notes, homeworks, todos)
    response = HttpResponse(
        json.dumps(payload, ensure_ascii=False, indent=2),
        content_type="application/json",
    )
    response["Content-Disposition"] = 'attachment; filename="edutoolshub-data-export.json"'
    response["Cache-Control"] = "no-store"
    return response


@login_required
def data_export_archive(request):
    """Download structured account data and owned private attachments as a ZIP."""
    output = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
    attachment_manifest = []
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        account_response = data_export(request)
        archive.writestr("account-data.json", account_response.content)
        attachments = [
            ("notes", item.pk, item.note_id, item.original_name, item.content_type, item.size, item.created_at, item.file)
            for item in NoteAttachment.objects.filter(note__user=request.user).select_related("note").order_by("pk")
        ] + [
            ("homework", item.pk, item.homework_id, item.original_name, item.content_type, item.size, item.created_at, item.file)
            for item in HomeworkAttachment.objects.filter(homework__user=request.user).select_related("homework").order_by("pk")
        ]
        for kind, attachment_id, parent_id, name, content_type, size, created_at, field_file in attachments:
            suffix = Path(name).suffix.lower()
            if suffix not in {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".txt"}:
                suffix = ""
            archive_path = f"attachments/{kind}/{parent_id}/{attachment_id}{suffix}"
            with field_file.open("rb") as source, archive.open(archive_path, "w") as target:
                while chunk := source.read(64 * 1024):
                    target.write(chunk)
            attachment_manifest.append({
                "kind": kind, "attachment_id": attachment_id, "parent_id": parent_id,
                "path": archive_path, "original_name": name,
                "content_type": content_type, "size": size, "created_at": created_at.isoformat(),
            })
        archive.writestr("manifest.json", json.dumps({
            "schema": "edutoolshub-export", "schema_version": 2,
            "exported_at": timezone.now().isoformat(),
            "account_data": "account-data.json", "attachments": attachment_manifest,
        }, ensure_ascii=False, indent=2))
    output.seek(0, 2)
    archive_size = output.tell()
    output.seek(0)
    with zipfile.ZipFile(output) as built_archive:
        built_infos = built_archive.infolist()
        uncompressed_size = sum(info.file_size for info in built_infos)
        exported_records = json.loads(built_archive.read("account-data.json").decode("utf-8"))["records"]
        record_count = sum(len(rows) for rows in exported_records.values())
        if (archive_size > MAX_ACCOUNT_ARCHIVE_BYTES
                or uncompressed_size > MAX_ACCOUNT_ARCHIVE_BYTES
                or len(built_infos) > MAX_ACCOUNT_ARCHIVE_MEMBERS
                or record_count > MAX_ACCOUNT_ARCHIVE_RECORDS
                or any(info.file_size > 10 * 1024 * 1024 for info in built_infos
                       if info.filename.startswith("attachments/"))):
            output.close()
            response = HttpResponse("This account export exceeds the supported archive limits.", status=413)
            response["Cache-Control"] = "no-store"
            response["X-Robots-Tag"] = "noindex, nofollow"
            return response
    output.seek(0)
    response = FileResponse(output, content_type="application/zip", as_attachment=True,
                            filename="edutoolshub-data-export.zip")
    response["Cache-Control"] = "no-store"
    response["X-Robots-Tag"] = "noindex, nofollow"
    return response


def _read_account_archive(upload):
    """Validate a versioned export completely before any account rows are changed."""
    if not upload or upload.size > MAX_ACCOUNT_ARCHIVE_BYTES:
        raise ValueError("Choose an EduToolsHub ZIP archive no larger than 100 MB.")
    raw_archive = upload.read(MAX_ACCOUNT_ARCHIVE_BYTES + 1)
    if len(raw_archive) > MAX_ACCOUNT_ARCHIVE_BYTES:
        raise ValueError("The archive exceeds the 100 MB limit.")
    try:
        archive = zipfile.ZipFile(BytesIO(raw_archive))
    except (zipfile.BadZipFile, OSError) as exc:
        raise ValueError("The selected file is not a valid ZIP archive.") from exc
    with archive:
        infos = archive.infolist()
        if not infos or len(infos) > MAX_ACCOUNT_ARCHIVE_MEMBERS:
            raise ValueError("The archive contains too many files or no files.")
        names = [info.filename for info in infos]
        if len(names) != len(set(names)):
            raise ValueError("The archive contains duplicate file paths.")
        total_size = 0
        for info in infos:
            parts = info.filename.split("/")
            if (info.is_dir() or "\\" in info.filename or "\x00" in info.filename
                    or info.filename.startswith("/") or any(part in {"", ".", ".."} for part in parts)
                    or info.flag_bits & 0x1):
                raise ValueError("The archive contains an unsafe or unsupported file entry.")
            total_size += info.file_size
            if total_size > MAX_ACCOUNT_ARCHIVE_BYTES:
                raise ValueError("The uncompressed archive exceeds the 100 MB limit.")
        if "manifest.json" not in names or "account-data.json" not in names:
            raise ValueError("This ZIP does not contain an EduToolsHub account export.")
        if archive.testzip() is not None:
            raise ValueError("The archive contains a damaged file.")
        try:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            payload = json.loads(archive.read("account-data.json").decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, KeyError, RuntimeError, RecursionError) as exc:
            raise ValueError("The archive's account data is not valid UTF-8 JSON.") from exc

        if (not isinstance(manifest, dict) or manifest.get("schema") != "edutoolshub-export"
                or manifest.get("schema_version") != 2
                or manifest.get("account_data") != "account-data.json"
                or not isinstance(payload, dict) or payload.get("schema_version") != 2
                or not isinstance(payload.get("account"), dict)):
            raise ValueError("This export version is not supported.")

        model_by_key = dict(DATA_ARCHIVE_MODELS)
        records = payload.get("records")
        if not isinstance(records, dict):
            raise ValueError("The export is missing required account records.")
        missing_record_keys = set(model_by_key) - set(records)
        if missing_record_keys <= {"ai_tutor_jobs"}:
            records.setdefault("ai_tutor_jobs", [])
        if set(records) != set(model_by_key):
            raise ValueError("The export is missing required account records.")
        record_ids = {}
        total_records = 0
        for key, model in DATA_ARCHIVE_MODELS:
            rows = records.get(key)
            if not isinstance(rows, list):
                raise ValueError("The export contains an invalid record list.")
            expected_fields = {
                field.name for field in model._meta.concrete_fields
                if not field.primary_key and field.name != "user"
            }
            legacy_optional_fields = set()
            legacy_defaults = {}
            if model is HomeWork and "notes" in expected_fields:
                legacy_optional_fields.add("notes")
                legacy_defaults["notes"] = ""
            if model in (HomeWork, Todo) and "mastery_rating" in expected_fields:
                legacy_optional_fields.add("mastery_rating")
                legacy_defaults["mastery_rating"] = 0
            if model is Flashcard and "buried_until" in expected_fields:
                legacy_optional_fields.add("buried_until")
                legacy_defaults["buried_until"] = None
            if model is Flashcard and "generated_by_ai" in expected_fields:
                legacy_optional_fields.add("generated_by_ai")
                legacy_defaults["generated_by_ai"] = False
            if model is Flashcard:
                for field_name, default_value in (("fsrs_state", None), ("fsrs_history_start_at", None)):
                    if field_name in expected_fields:
                        legacy_optional_fields.add(field_name)
                        legacy_defaults[field_name] = default_value
            if model is PracticeQuestion and "question_type" in expected_fields:
                legacy_optional_fields.add("question_type")
                legacy_defaults["question_type"] = "multiple_choice"
            if model is PracticeQuestion and "correct_indices" in expected_fields:
                legacy_optional_fields.add("correct_indices")
                legacy_defaults["correct_indices"] = None
            if model is PracticeQuestion and "distractor_explanations" in expected_fields:
                legacy_optional_fields.add("distractor_explanations")
                legacy_defaults["distractor_explanations"] = []
            if model is UserPreferences:
                for field_name, default_value in (
                    ("daily_review_target", 100),
                    ("daily_new_card_target", 20),
                    ("flashcard_max_interval_days", 3650),
                    ("flashcard_scheduler", "sm2"),
                    ("flashcard_desired_retention", "0.90"),
                    ("flashcard_learning_steps", "1m, 10m"),
                    ("flashcard_relearning_steps", "10m"),
                    ("dashboard_sections", [
                        "workload", "study_history", "today_tasks", "overdue_homework",
                        "upcoming_homework", "recent_notes", "recent_resources",
                    ]),
                ):
                    if field_name in expected_fields:
                        legacy_optional_fields.add(field_name)
                        legacy_defaults[field_name] = default_value
            if model is CalendarEvent:
                for field_name, default_value in (
                    ("study_plan_key", None),
                    ("planned_task", None),
                    ("planned_homework", None),
                    ("planned_minutes", 0),
                ):
                    if field_name in expected_fields:
                        legacy_optional_fields.add(field_name)
                        legacy_defaults[field_name] = default_value
            if model is AIStudyJob:
                for field_name, default_value in (
                    ("context_note", None),
                    ("context_title", ""),
                    ("context_text", ""),
                    ("response_style", "clear"),
                    ("answer_citations", []),
                    ("approved_draft_indices", []),
                ):
                    if field_name in expected_fields:
                        legacy_optional_fields.add(field_name)
                        legacy_defaults[field_name] = default_value
            identifiers = set()
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("fields"), dict):
                    raise ValueError("The export contains an invalid or duplicate record.")
                field_names = set(row["fields"])
                missing_fields = expected_fields - field_names
                if missing_fields and missing_fields <= legacy_optional_fields:
                    row["fields"].update({name: legacy_defaults[name] for name in missing_fields})
                if (set(row) != {"id", "fields"} or type(row["id"]) is not int or row["id"] < 1
                        or row["id"] in identifiers
                        or set(row["fields"]) != expected_fields):
                    raise ValueError("The export contains an invalid or duplicate record.")
                identifiers.add(row["id"])
                total_records += 1
                if total_records > MAX_ACCOUNT_ARCHIVE_RECORDS:
                    raise ValueError("The export contains too many account records.")
            record_ids[model] = identifiers

        for key, model in DATA_ARCHIVE_MODELS:
            for row in records[key]:
                for field in model._meta.concrete_fields:
                    if not field.is_relation or field.name == "user":
                        continue
                    related_id = row["fields"].get(field.name)
                    if related_id is None:
                        if not field.null:
                            raise ValueError("The export contains a missing required relationship.")
                        continue
                    if type(related_id) is not int or related_id not in record_ids.get(field.remote_field.model, set()):
                        raise ValueError("The export contains an invalid or foreign record relationship.")

        dependency_graph = {task_id: [] for task_id in record_ids[Todo]}
        for row in records["task_dependencies"]:
            todo_id = row["fields"]["todo"]
            prerequisite_id = row["fields"]["prerequisite"]
            if todo_id == prerequisite_id:
                raise ValueError("The export contains an invalid task dependency.")
            dependency_graph[todo_id].append(prerequisite_id)
        visited, active = set(), set()
        for start in dependency_graph:
            stack = [(start, False)]
            while stack:
                node, leaving = stack.pop()
                if leaving:
                    active.discard(node)
                    visited.add(node)
                elif node in active:
                    raise ValueError("The export contains a circular task dependency.")
                elif node not in visited:
                    active.add(node)
                    stack.append((node, True))
                    stack.extend((neighbor, False) for neighbor in dependency_graph[node])

        attachments = manifest.get("attachments")
        if not isinstance(attachments, list) or len(attachments) > MAX_ACCOUNT_ARCHIVE_MEMBERS - 2:
            raise ValueError("The export contains an invalid attachment list.")
        allowed_names = {"manifest.json", "account-data.json"}
        seen_attachment_ids = set()
        for item in attachments:
            required = {"kind", "attachment_id", "parent_id", "path", "original_name", "content_type", "size", "created_at"}
            if not isinstance(item, dict) or set(item) != required:
                raise ValueError("The export contains invalid attachment metadata.")
            kind = item["kind"]
            parent_id, attachment_id, size = item["parent_id"], item["attachment_id"], item["size"]
            if (kind not in {"notes", "homework"} or type(parent_id) is not int or parent_id < 1
                    or type(attachment_id) is not int or attachment_id < 1
                    or type(size) is not int or not 0 <= size <= 10 * 1024 * 1024
                    or not isinstance(item["content_type"], str) or len(item["content_type"]) > 80):
                raise ValueError("The export contains invalid attachment metadata.")
            if not isinstance(item["created_at"], str):
                raise ValueError("The export contains an invalid attachment timestamp.")
            try:
                attachment_created_at = datetime.fromisoformat(item["created_at"])
            except ValueError as exc:
                raise ValueError("The export contains an invalid attachment timestamp.") from exc
            if timezone.is_naive(attachment_created_at):
                raise ValueError("The export contains an invalid attachment timestamp.")
            parent_key = "notes" if kind == "notes" else "homework"
            if parent_id not in record_ids[model_by_key[parent_key]]:
                raise ValueError("An attachment points to a record outside this export.")
            original_name = item["original_name"]
            if (not isinstance(original_name, str) or not original_name or len(original_name) > 255
                    or "/" in original_name or "\\" in original_name or "\x00" in original_name):
                raise ValueError("The export contains an unsafe attachment name.")
            path = item["path"]
            suffix = Path(original_name).suffix.lower()
            if suffix not in {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".txt"}:
                raise ValueError("The export contains an unsupported attachment type.")
            expected_path = f"attachments/{kind}/{parent_id}/{attachment_id}{suffix}"
            if not isinstance(path, str) or path != expected_path or path in allowed_names or path not in names:
                raise ValueError("The export contains an unsafe attachment path.")
            key = (kind, attachment_id)
            if key in seen_attachment_ids or path in allowed_names:
                raise ValueError("The export contains duplicate attachments.")
            seen_attachment_ids.add(key)
            allowed_names.add(path)
            info = archive.getinfo(path)
            if info.file_size != size:
                raise ValueError("An attachment size does not match its manifest.")
            attachment_upload = SimpleUploadedFile(original_name, archive.read(path))
            attachment_form = NoteAttachmentForm(files={"file": attachment_upload})
            if not attachment_form.is_valid() or attachment_form.cleaned_data["content_type"] != item["content_type"]:
                raise ValueError("An attachment failed the private-file safety checks.")
        if set(names) != allowed_names:
            raise ValueError("The archive contains unlisted or missing files.")
        return raw_archive, payload, manifest


def _delete_account_records(user):
    """Remove only rows owned by user; attachment signals delete files after commit."""
    for model, filters in [
        (PracticeQuiz, {"user": user}),
        (Flashcard, {"user": user}),
        (StudySession, {"user": user}),
        (SavedResource, {"user": user}),
        (CalendarEvent, {"user": user}),
        (StudyGoal, {"user": user}),
        (Notification, {"user": user}),
        (UserPreferences, {"user": user}),
        (AIStudyJob, {"user": user}),
        (HomeWork, {"user": user}),
        (Todo, {"user": user}),
        (Notes, {"user": user}),
        (NoteFolder, {"user": user}),
    ]:
        model.objects.filter(**filters).delete()


def _has_cross_owner_account_references(user):
    """Refuse replacement when cascades could change rows owned by another user."""
    if (TodoDependency.objects.filter(todo__user=user).exclude(prerequisite__user=user).exists()
            or TodoDependency.objects.filter(prerequisite__user=user).exclude(todo__user=user).exists()):
        return True
    if (HomeworkStep.objects.filter(generated_todo__user=user).exclude(homework__user=user).exists()
            or StudySession.objects.filter(task__user=user).exclude(user=user).exists()
            or Todo.objects.filter(recurrence_source__user=user).exclude(user=user).exists()
            or HomeWork.objects.filter(recurrence_source__user=user).exclude(user=user).exists()
            or Flashcard.objects.filter(source_note__user=user).exclude(user=user).exists()
            or CalendarEvent.objects.filter(planned_task__user=user).exclude(user=user).exists()
            or CalendarEvent.objects.filter(planned_homework__user=user).exclude(user=user).exists()
            or PracticeQuiz.objects.filter(source_note__user=user).exclude(user=user).exists()
            or AIStudyJob.objects.filter(context_note__user=user).exclude(user=user).exists()
            or QuizAttempt.objects.filter(quiz__user=user).exclude(user=user).exists()):
        return True
    if (NoteLink.objects.filter(Q(source__user=user) | Q(target__user=user)).exclude(user=user).exists()
            or NoteLink.objects.filter(user=user).exclude(source__user=user, target__user=user).exists()
            or Notes.objects.filter(folder__user=user).exclude(user=user).exists()):
        return True
    return False


def _restore_account_records(user, records):
    model_maps = {model: {} for _, model in DATA_ARCHIVE_MODELS}
    pending = []
    for key, model in DATA_ARCHIVE_MODELS:
        has_user = any(field.name == "user" for field in model._meta.concrete_fields)
        for row in records[key]:
            values = {"user": user} if has_user else {}
            for field in model._meta.concrete_fields:
                if field.primary_key or field.name == "user":
                    continue
                raw_value = row["fields"][field.name]
                if field.is_relation:
                    if raw_value is None:
                        values[field.name] = None
                        continue
                    related = model_maps.get(field.remote_field.model, {}).get(raw_value)
                    if related is None:
                        if not field.null:
                            raise ValueError("The export's record relationships cannot be restored safely.")
                        values[field.name] = None
                        pending.append((model, row["id"], field.name, raw_value))
                    else:
                        values[field.name] = related
                else:
                    values[field.attname] = field.to_python(raw_value)
            instance = model(**values)
            if model is AIStudyJob and values.get("status") in {"pending", "processing"}:
                instance.status = "failed"
                instance.failure_code = "archived_request"
            instance.full_clean()
            instance.save(force_insert=True)
            model_maps[model][row["id"]] = instance
            auto_values = {}
            for field in model._meta.concrete_fields:
                if getattr(field, "auto_now", False) or getattr(field, "auto_now_add", False):
                    raw_value = row["fields"][field.name]
                    auto_values[field.attname] = field.to_python(raw_value)
            if auto_values:
                model.objects.filter(pk=instance.pk).update(**auto_values)

    for model, old_id, field_name, related_id in pending:
        instance = model_maps[model][old_id]
        field = model._meta.get_field(field_name)
        related = model_maps[field.remote_field.model].get(related_id)
        if related is None:
            raise ValueError("The export's record relationships cannot be restored safely.")
        setattr(instance, field_name, related)
        instance.save(update_fields=[field_name])
    return model_maps


def _restore_account_attachments(
    archive_bytes, manifest, model_maps, created_files
):
    with zipfile.ZipFile(BytesIO(archive_bytes)) as archive:
        for attachment_info in manifest["attachments"]:
            content = archive.read(attachment_info["path"])
            upload = SimpleUploadedFile(attachment_info["original_name"], content)
            form = NoteAttachmentForm(files={"file": upload})
            if not form.is_valid():
                raise ValueError("An attachment failed the private-file safety checks.")
            parent_model = Notes if attachment_info["kind"] == "notes" else HomeWork
            parent = model_maps[parent_model].get(attachment_info["parent_id"])
            if parent is None:
                raise ValueError("An attachment does not belong to an imported record.")
            attachment_model = (
                NoteAttachment
                if attachment_info["kind"] == "notes"
                else HomeworkAttachment
            )
            parent_field = "note" if attachment_info["kind"] == "notes" else "homework"
            attachment = attachment_model(
                **{parent_field: parent},
                original_name=attachment_info["original_name"],
                content_type=form.cleaned_data["content_type"], size=len(content),
            )
            attachment.file.save(
                attachment_info["original_name"], upload, save=False
            )
            created_files.append((attachment.file.storage, attachment.file.name))
            attachment.save(force_insert=True)
            created_at = datetime.fromisoformat(attachment_info["created_at"])
            attachment_model.objects.filter(pk=attachment.pk).update(created_at=created_at)


def _consume_account_import_confirmation(user_id, nonce, archive_digest):
    """Atomically consume a user/session confirmation; concurrent replays can win once only."""
    now = timezone.now()
    return DataImportConfirmation.objects.filter(
        user_id=user_id, nonce=nonce, archive_sha256=archive_digest,
        expires_at__gt=now, consumed_at__isnull=True,
    ).update(consumed_at=now) == 1


@login_required
@require_http_methods(["GET", "POST"])
def data_import(request):
    context = {"validated": False, "error": "", "counts": {}, "confirmation_token": ""}
    if request.method == "GET":
        request.session.pop("account_import_confirmation_nonce", None)
        return render(request, "dashboard/data_import.html", context)
    upload = request.FILES.get("archive")
    try:
        archive_bytes, payload, manifest = _read_account_archive(upload)
    except (ValueError, TypeError, OverflowError, OSError, zipfile.BadZipFile) as exc:
        context["error"] = str(exc)
        return render(request, "dashboard/data_import.html", context, status=400)

    context["validated"] = True
    context["counts"] = {key: len(rows) for key, rows in payload["records"].items() if rows}
    archive_digest = hashlib.sha256(archive_bytes).hexdigest()
    token = request.POST.get("confirmation_token", "")
    if not token:
        now = timezone.now()
        DataImportConfirmation.objects.filter(expires_at__lte=now).delete()
        confirmation_record = DataImportConfirmation.objects.create(
            user=request.user, archive_sha256=archive_digest,
            expires_at=now + timedelta(minutes=15),
        )
        nonce = str(confirmation_record.nonce)
        request.session["account_import_confirmation_nonce"] = nonce
        context["confirmation_token"] = signing.dumps(
            {"user_id": request.user.pk, "archive_sha256": archive_digest, "nonce": nonce},
            salt="edutoolshub.account-data-import",
        )
        return render(request, "dashboard/data_import.html", context)
    try:
        confirmation = signing.loads(
            token, salt="edutoolshub.account-data-import", max_age=15 * 60,
        )
    except signing.BadSignature:
        context["error"] = "The confirmation expired or is invalid. Validate the backup again before replacing data."
        return render(request, "dashboard/data_import.html", context, status=400)
    if (confirmation.get("user_id") != request.user.pk
            or confirmation.get("archive_sha256") != archive_digest
            or not confirmation.get("nonce")
            or confirmation.get("nonce") != request.session.get("account_import_confirmation_nonce")):
        request.session.pop("account_import_confirmation_nonce", None)
        context["error"] = "The selected archive changed after validation. Validate it again before replacing data."
        return render(request, "dashboard/data_import.html", context, status=400)
    if request.POST.get("confirm_replace") != "yes":
        context["confirmation_token"] = token
        return render(request, "dashboard/data_import.html", context)

    created_files = []
    try:
        with transaction.atomic():
            if not _consume_account_import_confirmation(
                request.user.pk, confirmation["nonce"], archive_digest,
            ):
                raise ValueError("The confirmation has expired or has already been used.")
            request.session.pop("account_import_confirmation_nonce", None)
            if _has_cross_owner_account_references(request.user):
                raise ValueError("The account has an invalid cross-owner relationship.")
            _delete_account_records(request.user)
            model_maps = _restore_account_records(request.user, payload["records"])
            _restore_account_attachments(
                archive_bytes, manifest, model_maps, created_files
            )
    except (ValueError, TypeError, OverflowError, ValidationError, OSError, DatabaseError) as exc:
        for storage, name in created_files:
            storage.delete(name)
        context["error"] = "The backup could not be restored. Your existing account data was left unchanged."
        return render(request, "dashboard/data_import.html", context, status=400)

    messages.success(request, "Your account data was restored from the validated backup.")
    return redirect("profile")


@login_required
@require_http_methods(["GET", "POST"])
def flashcards(request):
    if request.method == "POST":
        form = FlashcardForm(request.POST, user=request.user)
        if form.is_valid():
            card = form.save(commit=False)
            card.user = request.user
            card.save()
            messages.success(request, "Flashcard added to your review queue.")
            return redirect("flashcards")
    else:
        form = FlashcardForm(user=request.user)
    return render(request, "dashboard/flashcards.html", _flashcard_review_context(request.user, form))


@login_required
@require_http_methods(["GET", "POST"])
def edit_generated_flashcard(request, pk):
    card = get_object_or_404(
        Flashcard, pk=pk, user=request.user, generated_by_ai=True,
    )
    edit_form = FlashcardForm(
        request.POST or None, user=request.user, instance=card,
    )
    if request.method == "POST" and edit_form.is_valid():
        # The model form only exposes question, answer, subject, and source_note.
        # Scheduler state, review history, and generated provenance are retained.
        edit_form.save()
        messages.success(request, "AI-generated flashcard updated. Review history and schedule were preserved.")
        return redirect("flashcards")
    create_form = FlashcardForm(user=request.user)
    return render(request, "dashboard/flashcards.html", _flashcard_review_context(
        request.user, create_form, edit_form=edit_form, editing_card=card,
    ))


@login_required
@require_POST
def delete_generated_flashcard(request, pk):
    with transaction.atomic():
        card = get_object_or_404(
            Flashcard.objects.select_for_update(),
            pk=pk, user=request.user, generated_by_ai=True,
        )
        form = GeneratedFlashcardDeleteForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Confirm permanent deletion to remove this card and its review history.")
            return redirect("flashcards")
        card.delete()
    messages.success(request, "AI-generated flashcard and its review history were permanently deleted.")
    return redirect("flashcards")


def _flashcard_review_context(
    user, form, reschedule_form=None, reschedule_card_id=None,
    edit_form=None, editing_card=None,
):
    """Build the owner's daily-budgeted queue and card management lists."""
    preferences = UserPreferences.objects.filter(user=user).first() or UserPreferences()
    current_timezone = timezone.get_current_timezone()
    now = timezone.now()
    local_today = timezone.localdate(now)

    first_review = FlashcardReview.objects.filter(card_id=OuterRef("card_id")).order_by(
        "reviewed_at", "pk"
    )
    first_review_id = Subquery(first_review.values("pk")[:1])
    first_reviewed_at = Subquery(first_review.values("reviewed_at")[:1])
    todays_reviews = FlashcardReview.objects.filter(card__user=user).annotate(
        local_review_date=TruncDate("reviewed_at", tzinfo=current_timezone),
        first_review_id=first_review_id,
        first_review_local_date=TruncDate(
            first_reviewed_at, tzinfo=current_timezone
        ),
    ).filter(local_review_date=local_today)
    new_cards_introduced_today = (
        todays_reviews.filter(pk=F("first_review_id"))
        .values("card_id").distinct().count()
    )
    reviews_completed_today = todays_reviews.exclude(
        Q(pk=F("first_review_id"), first_review_local_date=local_today)
    ).count()
    new_cards_remaining_today = max(
        0, preferences.daily_new_card_target - new_cards_introduced_today
    )
    reviews_remaining_today = max(
        0, preferences.daily_review_target - reviews_completed_today
    )

    cards = Flashcard.objects.filter(user=user, is_archived=False)
    due_cards = cards.filter(is_suspended=False, due_at__lte=now).filter(
        Q(buried_until__isnull=True) | Q(buried_until__lte=now)
    )
    latest_rating = Subquery(
        FlashcardReview.objects.filter(card_id=OuterRef("pk"))
        .order_by("-reviewed_at", "-pk")
        .values("rating")[:1]
    )
    categorized_due = due_cards.annotate(
        latest_review_rating=latest_rating,
        local_due_date=TruncDate("due_at", tzinfo=current_timezone),
    )
    available_due_count = categorized_due.count()
    reviewed_due_cards = list(
        categorized_due.filter(latest_review_rating__isnull=False)
        .select_related("source_note")
        .prefetch_related("reviews", "source_note__attachments")[
            :min(reviews_remaining_today, FLASHCARD_REVIEW_QUEUE_LIMIT)
        ]
    )
    new_queue_limit = min(
        new_cards_remaining_today,
        max(0, FLASHCARD_REVIEW_QUEUE_LIMIT - len(reviewed_due_cards)),
    )
    new_due_cards = list(
        categorized_due.filter(latest_review_rating__isnull=True)
        .select_related("source_note")
        .prefetch_related("reviews", "source_note__attachments")[:new_queue_limit]
    )
    due_card_list = reviewed_due_cards + new_due_cards
    queue_state_counts = {"new": 0, "learning": 0, "relearning": 0, "overdue": 0, "due": 0}
    for card in due_card_list:
        card.has_cloze = has_cloze_markup(card.question)
        card.cloze_prompt = cloze_prompt(card.question) if card.has_cloze else card.question
        card.question_code = fenced_code_content(card.question)
        card.answer_code = fenced_code_content(card.answer)
        card.image_attachments = [
            attachment for attachment in card.source_note.attachments.all()
            if attachment.content_type in {"image/png", "image/jpeg", "image/webp"}
        ] if card.source_note_id else []
        if card.latest_review_rating is None:
            card.queue_state = "new"
        elif card.local_due_date < local_today:
            card.queue_state = "overdue"
        elif preferences.flashcard_scheduler == "fsrs" and card.fsrs_state:
            card.queue_state = {1: "learning", 2: "due", 3: "relearning"}.get(
                card.fsrs_state.get("state"), "due"
            )
        elif (
            card.latest_review_rating == "again"
            and card.repetitions == 0
            and card.interval_days == 0
        ):
            card.queue_state = "relearning"
        elif card.latest_review_rating in {"hard", "good", "easy"} and card.repetitions > 0 and card.interval_days <= 1:
            card.queue_state = "learning"
        else:
            card.queue_state = "due"
        queue_state_counts[card.queue_state] += 1
    return {
        "form": form,
        "now": now,
        "due_cards": due_card_list,
        "due_count": len(due_card_list),
        "available_due_count": available_due_count,
        "deferred_due_count": max(0, available_due_count - len(due_card_list)),
        "queue_state_counts": queue_state_counts,
        "daily_review_target": preferences.daily_review_target,
        "reviews_completed_today": reviews_completed_today,
        "reviews_remaining_today": reviews_remaining_today,
        "daily_new_card_target": preferences.daily_new_card_target,
        "flashcard_max_interval_days": preferences.flashcard_max_interval_days,
        "flashcard_scheduler": preferences.flashcard_scheduler,
        "flashcard_desired_retention": preferences.flashcard_desired_retention,
        "flashcard_learning_steps": preferences.flashcard_learning_steps,
        "flashcard_relearning_steps": preferences.flashcard_relearning_steps,
        "new_cards_introduced_today": new_cards_introduced_today,
        "new_cards_remaining_today": new_cards_remaining_today,
        "cards": cards.select_related("source_note").prefetch_related("reviews")[:100],
        "archived_cards": Flashcard.objects.filter(
            user=user, is_archived=True
        ).prefetch_related("reviews")[:100],
        "reschedule_card_id": reschedule_card_id,
        "reschedule_form": reschedule_form,
        "reschedule_errors": reschedule_form.errors.get("due_at", []) if reschedule_form else [],
        "edit_form": edit_form,
        "editing_card": editing_card,
    }


@login_required
@require_POST
def review_flashcard(request, pk):
    rating = request.POST.get("rating")
    if rating not in {"again", "hard", "good", "easy"}:
        return HttpResponseBadRequest("Invalid review rating.")
    submission_key = request.POST.get("submission_key", "")
    if len(submission_key) != 32 or not submission_key.isalnum():
        return HttpResponseBadRequest("Invalid review submission key.")
    with transaction.atomic():
        card = get_object_or_404(
            Flashcard.objects.select_for_update().filter(
                Q(buried_until__isnull=True) | Q(buried_until__lte=timezone.now())
            ),
            pk=pk, user=request.user, is_archived=False, is_suspended=False,
        )
        preferences = UserPreferences.objects.filter(user=request.user).first() or UserPreferences()
        review, created = FlashcardReview.objects.get_or_create(
            card=card, submission_key=submission_key,
            defaults={
                "rating": rating,
                "scheduler_version": (
                    FSRS_SCHEDULER_VERSION if preferences.flashcard_scheduler == "fsrs"
                    else SCHEDULER_VERSION
                ),
            },
        )
        if created:
            if preferences.flashcard_scheduler == "fsrs":
                historical_reviews = card.reviews.exclude(pk=review.pk).order_by("reviewed_at", "pk")
                schedule = next_fsrs_schedule(
                    card, rating, preferences, reviewed_at=review.reviewed_at,
                    history=historical_reviews,
                )
            else:
                schedule = next_schedule(
                    card, rating, reviewed_at=review.reviewed_at,
                    max_interval_days=preferences.flashcard_max_interval_days,
                )
                # If the account switches back to SM-2, future FSRS opt-in will
                # rebuild state from the immutable review history.
                schedule["fsrs_state"] = None
            for field, value in schedule.items():
                setattr(card, field, value)
            card.save(update_fields=list(schedule))
    return redirect("flashcards")


@login_required
@require_POST
def toggle_flashcard_suspension(request, pk):
    card = get_object_or_404(Flashcard, pk=pk, user=request.user, is_archived=False)
    card.is_suspended = not card.is_suspended
    card.save(update_fields=["is_suspended"])
    return redirect("flashcards")


@login_required
@require_POST
def toggle_flashcard_bury(request, pk):
    now = timezone.now()
    action = request.POST.get("action")
    if action not in {"bury", "unbury"}:
        return HttpResponseBadRequest("Invalid bury action.")
    with transaction.atomic():
        card = get_object_or_404(
            Flashcard.objects.select_for_update(),
            pk=pk, user=request.user, is_archived=False,
        )
        if action == "unbury":
            card.buried_until = None
        elif not card.buried_until or card.buried_until <= now:
            card.buried_until = now + timedelta(hours=24)
        card.save(update_fields=["buried_until"])
    return redirect("flashcards")


@login_required
@require_POST
def archive_flashcard(request, pk):
    card = get_object_or_404(Flashcard, pk=pk, user=request.user)
    card.is_archived = True
    card.save(update_fields=["is_archived"])
    return redirect("flashcards")


@login_required
@require_POST
def reset_flashcard(request, pk):
    if request.POST.get("confirm_reset") != "yes":
        return HttpResponseBadRequest("Confirm the flashcard schedule reset first.")
    with transaction.atomic():
        card = get_object_or_404(
            Flashcard.objects.select_for_update(),
            pk=pk,
            user=request.user,
            is_archived=False,
        )
        card.due_at = timezone.now()
        card.interval_days = 0
        card.ease_factor = 250
        card.repetitions = 0
        card.fsrs_state = None
        card.fsrs_history_start_at = timezone.now()
        card.save(update_fields=[
            "due_at", "interval_days", "ease_factor", "repetitions",
            "fsrs_state", "fsrs_history_start_at",
        ])
    messages.success(request, "Flashcard schedule reset. Review history was kept.")
    return redirect("flashcards")


@login_required
@require_POST
def restore_flashcard(request, pk):
    with transaction.atomic():
        card = get_object_or_404(
            Flashcard.objects.select_for_update(),
            pk=pk,
            user=request.user,
            is_archived=True,
        )
        card.is_archived = False
        card.save(update_fields=["is_archived"])
    messages.success(request, "Flashcard restored with its schedule and review history.")
    return redirect("flashcards")


@login_required
@require_POST
def reschedule_flashcard(request, pk):
    card = get_object_or_404(
        Flashcard, pk=pk, user=request.user, is_archived=False
    )
    form = FlashcardRescheduleForm(request.POST)
    if form.is_valid():
        with transaction.atomic():
            card = get_object_or_404(
                Flashcard.objects.select_for_update(),
                pk=pk,
                user=request.user,
                is_archived=False,
            )
            card.due_at = form.cleaned_data["due_at"]
            update_fields = ["due_at"]
            if card.fsrs_state:
                card.fsrs_state["due"] = card.due_at.astimezone(datetime_timezone.utc).isoformat()
                update_fields.append("fsrs_state")
            card.save(update_fields=update_fields)
        messages.success(request, "Flashcard due date updated. Review history was kept.")
        return redirect("flashcards")

    context = _flashcard_review_context(
        request.user,
        FlashcardForm(user=request.user),
        reschedule_form=form,
        reschedule_card_id=card.pk,
    )
    return render(request, "dashboard/flashcards.html", context)


def _save_practice_question(quiz, form, question=None):
    question = question or PracticeQuestion(quiz=quiz)
    question.prompt = form.cleaned_data["prompt"]
    question.question_type = form.cleaned_data["question_format"]
    question.choices = form.cleaned_data["choices"]
    question.correct_index = form.cleaned_data["correct_index"] - 1
    question.correct_indices = form.cleaned_data["correct_indices"]
    question.distractor_explanations = form.cleaned_data["distractor_explanations"]
    question.explanation = form.cleaned_data["explanation"]
    question.save()
    return question


def _quiz_question_initial(question):
    return {
        "question_format": question.question_type,
        "prompt": question.prompt,
        "choices": "\n".join(question.choices),
        "correct_index": question.correct_index + 1,
        "correct_indices": ", ".join(str(index + 1) for index in (question.correct_indices or [])),
        "distractor_explanations": "\n".join(question.distractor_explanations),
        "explanation": question.explanation,
    }


@login_required
@require_http_methods(["GET", "POST"])
def practice_quizzes(request):
    if request.method == "POST":
        form = PracticeQuizForm(request.POST, user=request.user)
        if form.is_valid():
            with transaction.atomic():
                quiz = PracticeQuiz.objects.create(
                    user=request.user, title=form.cleaned_data["title"],
                    source_note=form.cleaned_data["source_note"],
                    difficulty=form.cleaned_data["difficulty"],
                    time_limit_minutes=form.cleaned_data["time_limit_minutes"],
                    show_answers_on_results=form.cleaned_data["show_answers_on_results"],
                )
                _save_practice_question(quiz, form)
            return redirect("practice-quiz", pk=quiz.pk)
    else:
        form = PracticeQuizForm(user=request.user)
    quizzes = PracticeQuiz.objects.filter(user=request.user).select_related("source_note").prefetch_related("questions")
    return render(request, "dashboard/practice_quizzes.html", {"form": form, "quizzes": quizzes})


@login_required
@require_http_methods(["GET", "POST"])
def practice_question_add(request, pk):
    quiz = get_object_or_404(PracticeQuiz, pk=pk, user=request.user)
    form = PracticeQuestionForm(request.POST or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            quiz = PracticeQuiz.objects.select_for_update().get(pk=pk, user=request.user)
            if quiz.attempts.filter(user=request.user).exists():
                messages.error(request, "Questions are locked after the first attempt to preserve its result history.")
            elif quiz.questions.count() >= MAX_QUESTIONS_PER_QUIZ:
                messages.error(request, "A quiz can contain at most 100 questions.")
            else:
                _save_practice_question(quiz, form)
                messages.success(request, "Question added to the quiz.")
        return redirect("practice-quiz", pk=quiz.pk)
    return render(request, "dashboard/practice_question_form.html", {
        "quiz": quiz, "form": form, "heading": "Add a question",
    })


@login_required
@require_http_methods(["GET", "POST"])
def practice_question_edit(request, pk, question_pk):
    question = get_object_or_404(
        PracticeQuestion.objects.select_related("quiz"),
        pk=question_pk, quiz_id=pk, quiz__user=request.user,
    )
    form = PracticeQuestionForm(
        request.POST or None, user=request.user,
        initial=_quiz_question_initial(question),
    )
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            quiz = PracticeQuiz.objects.select_for_update().get(pk=pk, user=request.user)
            if quiz.attempts.filter(user=request.user).exists():
                messages.error(request, "Questions are locked after the first attempt to preserve its result history.")
            else:
                question = get_object_or_404(PracticeQuestion, pk=question_pk, quiz=quiz)
                _save_practice_question(quiz, form, question)
                messages.success(request, "Question updated.")
        return redirect("practice-quiz", pk=pk)
    return render(request, "dashboard/practice_question_form.html", {
        "quiz": question.quiz, "form": form, "heading": "Edit a question",
    })


@login_required
@require_POST
def practice_question_delete(request, pk, question_pk):
    with transaction.atomic():
        quiz = get_object_or_404(
            PracticeQuiz.objects.select_for_update(), pk=pk, user=request.user,
        )
        question = get_object_or_404(PracticeQuestion, pk=question_pk, quiz=quiz)
        if quiz.attempts.filter(user=request.user).exists():
            messages.error(request, "Questions are locked after the first attempt to preserve its result history.")
        elif quiz.questions.count() <= 1:
            messages.error(request, "A quiz must keep at least one question.")
        else:
            question.delete()
            messages.success(request, "Question deleted.")
    return redirect("practice-quiz", pk=pk)


def _quiz_attempt_history(quiz, user, limit=10):
    """Return recent owner-scoped attempts in chronological order with factual percentages."""
    attempts = list(
        QuizAttempt.objects.filter(quiz=quiz, user=user, quiz__user=user)
        .order_by("-submitted_at", "-pk")[:limit]
    )
    for attempt in attempts:
        attempt.score_percentage = round(attempt.score * 100 / attempt.question_count) if attempt.question_count else 0
    return list(reversed(attempts))


def _quiz_question_result(question, attempt):
    """Build the learner's selected and correct answer display for one question."""
    answer = attempt.answers[str(question.pk)]
    is_multiple_select = question.question_type == "multiple_select"
    is_text_answer = question.question_type in {"short_answer", "fill_in_blank"}

    if is_multiple_select:
        selected_answer = ", ".join(
            question.choices[index] for index in answer
        )
        correct_answer = ", ".join(
            question.choices[index] for index in question.correct_indices
        )
        is_correct = sorted(answer) == sorted(question.correct_indices)
    elif is_text_answer:
        selected_answer = answer
        correct_answer = question.choices[0]
        normalized_answer = answer.strip().casefold()
        accepted_answers = {
            choice.strip().casefold() for choice in question.choices
        }
        is_correct = normalized_answer in accepted_answers
    else:
        selected_answer = question.choices[answer]
        correct_answer = question.choices[question.correct_index]
        is_correct = answer == question.correct_index

    distractor_explanation = ""
    if (
        question.question_type == "multiple_choice"
        and answer != question.correct_index
        and len(question.distractor_explanations) == len(question.choices)
    ):
        distractor_explanation = question.distractor_explanations[answer]

    return {
        "question": question,
        "selected": selected_answer,
        "correct": correct_answer,
        "is_correct": is_correct,
        "distractor_explanation": distractor_explanation,
    }


@login_required
@require_http_methods(["GET", "POST"])
def practice_quiz(request, pk):
    quiz = get_object_or_404(PracticeQuiz, pk=pk, user=request.user)
    if request.method == "POST":
        submission_key = request.POST.get("submission_key", "")
        if len(submission_key) != 32 or not submission_key.isalnum():
            return HttpResponseBadRequest("Invalid attempt submission key.")
        with transaction.atomic():
            quiz = get_object_or_404(
                PracticeQuiz.objects.select_for_update(), pk=pk, user=request.user,
            )
            questions = list(quiz.questions.all())
            answers, score = {}, 0
            for question in questions:
                field_name = f"question_{question.pk}"
                if question.question_type == "multiple_select":
                    values = request.POST.getlist(field_name)
                    if (not values or any(not value.isdecimal() for value in values)
                            or len(values) != len(set(values))
                            or any(int(value) not in range(len(question.choices)) for value in values)):
                        return HttpResponseBadRequest("Select one or more listed answers.")
                    answer = sorted(int(value) for value in values)
                    answers[str(question.pk)] = answer
                    score += answer == sorted(question.correct_indices)
                    continue
                value = request.POST.get(field_name, "")
                if question.question_type in {"short_answer", "fill_in_blank"}:
                    if not value.strip() or len(value) > 2000:
                        return HttpResponseBadRequest("Enter a text answer of up to 2,000 characters.")
                    answers[str(question.pk)] = value
                    normalized = value.strip().casefold()
                    score += normalized in {choice.strip().casefold() for choice in question.choices}
                else:
                    if not value.isdecimal() or int(value) not in range(len(question.choices)):
                        return HttpResponseBadRequest("Answer each question with a listed choice.")
                    answer = int(value)
                    answers[str(question.pk)] = answer
                    score += answer == question.correct_index
            QuizAttempt.objects.get_or_create(
                quiz=quiz, user=request.user, submission_key=submission_key,
                defaults={"answers": answers, "score": score, "question_count": len(questions)},
            )
        attempt = QuizAttempt.objects.get(quiz=quiz, user=request.user, submission_key=submission_key)
        return render(request, "dashboard/practice_quiz_result.html", {
            "quiz": quiz, "attempt": attempt,
            "show_answers": quiz.show_answers_on_results,
            "attempt_history": _quiz_attempt_history(quiz, request.user),
            "has_text_answer": any(question.question_type in {"short_answer", "fill_in_blank"} for question in questions),
            "results": [
                _quiz_question_result(question, attempt)
                for question in questions
            ],
        })
    questions = list(quiz.questions.all())
    return render(request, "dashboard/practice_quiz.html", {
        "quiz": quiz, "questions": questions, "submission_key": uuid.uuid4().hex,
        "quiz_timer_seconds": (quiz.time_limit_minutes * 60 if quiz.time_limit_minutes else 0),
        "attempt_history": _quiz_attempt_history(quiz, request.user),
        "questions_locked": quiz.attempts.filter(user=request.user).exists(),
        "can_add_question": len(questions) < MAX_QUESTIONS_PER_QUIZ,
    })


@login_required
def study_mode(request):
    sessions = StudySession.objects.filter(user=request.user).select_related("task")
    active_session = sessions.filter(is_active=True).first()
    today = timezone.localdate()
    week_start = today - timedelta(days=today.weekday())
    today_seconds = sum(
        item.duration_seconds for item in sessions.filter(started_at__date=today)
    )
    week_seconds = sum(
        item.duration_seconds for item in sessions.filter(started_at__date__gte=week_start)
    )
    daily_seconds = today_seconds
    goal, _created = StudyGoal.objects.get_or_create(user=request.user)
    study_days = {
        timezone.localtime(started).date()
        for started in sessions.filter(ended_at__isnull=False)
        .order_by("-started_at").values_list("started_at", flat=True)[:366]
    }
    streak_end = today if today in study_days else today - timedelta(days=1)
    current_streak = 0
    while streak_end in study_days:
        current_streak += 1
        streak_end -= timedelta(days=1)
    activity_start = today - timedelta(days=6)
    activity = {
        activity_day: {"study_minutes": 0, "flashcard_reviews": 0, "quiz_attempts": 0}
        for activity_day in (activity_start + timedelta(days=offset) for offset in range(7))
    }
    activity_sessions = StudySession.objects.filter(
        user=request.user, ended_at__isnull=False,
        started_at__date__gte=activity_start, started_at__date__lte=today,
    ).only("started_at", "ended_at", "paused_seconds").iterator()
    for session in activity_sessions:
        activity_day = timezone.localtime(session.started_at).date()
        if activity_day in activity:
            activity[activity_day]["study_minutes"] += session.duration_seconds // 60
    review_totals = FlashcardReview.objects.filter(
        card__user=request.user,
        reviewed_at__date__gte=activity_start, reviewed_at__date__lte=today,
    ).annotate(activity_day=TruncDate("reviewed_at")).values("activity_day").annotate(total=Count("pk"))
    for row in review_totals:
        activity[row["activity_day"]]["flashcard_reviews"] = row["total"]
    attempt_totals = QuizAttempt.objects.filter(
        user=request.user,
        submitted_at__date__gte=activity_start, submitted_at__date__lte=today,
    ).annotate(activity_day=TruncDate("submitted_at")).values("activity_day").annotate(total=Count("pk"))
    for row in attempt_totals:
        activity[row["activity_day"]]["quiz_attempts"] = row["total"]
    study_activity = [
        {"date": activity_day, **counts}
        for activity_day, counts in activity.items()
    ]
    return render(request, "dashboard/study_mode.html", {
        "active_session": active_session,
        "sessions": sessions[:20],
        "today_minutes": today_seconds // 60,
        "week_minutes": week_seconds // 60,
        "goal": goal,
        "goal_form": StudyGoalForm(instance=goal),
        "daily_goal_met": daily_seconds >= goal.daily_minutes * 60,
        "weekly_goal_met": week_seconds >= goal.weekly_minutes * 60,
        "current_streak": current_streak,
        "study_activity": study_activity,
        "form": StudySessionForm(user=request.user),
    })


def _due_flashcard_review_plan_count(user, now, preferences):
    current_timezone = timezone.get_current_timezone()
    today = timezone.localdate(now)
    first_review = FlashcardReview.objects.filter(
        card_id=OuterRef("card_id"),
    ).order_by("reviewed_at", "pk")
    todays_reviews = FlashcardReview.objects.filter(card__user=user).annotate(
        local_review_date=TruncDate("reviewed_at", tzinfo=current_timezone),
        first_review_id=Subquery(first_review.values("pk")[:1]),
        first_review_date=TruncDate(
            Subquery(first_review.values("reviewed_at")[:1]), tzinfo=current_timezone,
        ),
    ).filter(local_review_date=today)
    reviews_completed_today = todays_reviews.exclude(
        Q(pk=F("first_review_id"), first_review_date=today)
    ).count()
    remaining_today = max(0, preferences.daily_review_target - reviews_completed_today)

    first_review_for_card = FlashcardReview.objects.filter(
        card_id=OuterRef("pk"),
    ).order_by("reviewed_at", "pk").values("pk")[:1]
    due_reviews = Flashcard.objects.filter(
        user=user, is_archived=False, is_suspended=False, due_at__lte=now,
    ).filter(
        Q(buried_until__isnull=True) | Q(buried_until__lte=now),
    ).annotate(first_review_id=Subquery(first_review_for_card)).exclude(
        first_review_id__isnull=True,
    ).count()
    if remaining_today:
        return min(due_reviews, remaining_today), 0
    return min(due_reviews, preferences.daily_review_target), 1


def _study_plan_context(user, rejected_keys=()):
    now = timezone.localtime()
    horizon_end = now + timedelta(days=15)
    tasks = Todo.objects.filter(
        user=user, is_archived=False, is_finished=False, due__gt=now,
    ).order_by("due", "priority", "pk")
    assignments = HomeWork.objects.filter(
        user=user, is_archived=False, is_finished=False, due__gt=now,
    ).order_by("due", "priority", "pk")
    events = CalendarEvent.objects.filter(user=user).filter(
        Q(starts_at__lt=horizon_end, ends_at__gt=now)
        | Q(recurrence__in=("weekly", "monthly"), starts_at__lt=horizon_end)
        | Q(planned_task__isnull=False)
        | Q(planned_homework__isnull=False)
    ).select_related("planned_task", "planned_homework")
    preferences, _created = UserPreferences.objects.get_or_create(user=user)
    suggestions = build_study_plan(
        tasks=tasks,
        assignments=assignments,
        events=events,
        now=now,
        zone=timezone.get_current_timezone(),
        available_start=preferences.preferred_study_start,
        available_end=preferences.preferred_study_end,
        horizon_days=14,
    )
    review_count, earliest_review_day = _due_flashcard_review_plan_count(
        user, timezone.now(), preferences,
    )
    review_session_exists = any(
        event.title == "Flashcard review session" and event.ends_at > timezone.now()
        for event in events
    )
    if review_count and not review_session_exists:
        review_suggestion = build_flashcard_review_suggestion(
            user_id=user.pk,
            review_count=review_count,
            events=events,
            existing_suggestions=suggestions,
            now=now,
            zone=timezone.get_current_timezone(),
            available_start=preferences.preferred_study_start,
            available_end=preferences.preferred_study_end,
            horizon_days=14,
            earliest_day_offset=earliest_review_day,
        )
        if review_suggestion:
            suggestions.append(review_suggestion)
    planned_minutes = {}
    for event in events:
        if event.planned_task_id:
            planned_minutes[("task", event.planned_task_id)] = (
                planned_minutes.get(("task", event.planned_task_id), 0) + event.planned_minutes
            )
        if event.planned_homework_id:
            planned_minutes[("assignment", event.planned_homework_id)] = (
                planned_minutes.get(("assignment", event.planned_homework_id), 0) + event.planned_minutes
            )
    for suggestion in suggestions:
        key = (suggestion["kind"], suggestion["item_id"])
        planned_minutes[key] = planned_minutes.get(key, 0) + suggestion["minutes"]
    unscheduled = []
    for kind, items in (("task", tasks), ("assignment", assignments)):
        for item in items:
            remaining = max(
                0, int(item.estimated_minutes or 0)
                - planned_minutes.get((kind, item.pk), 0)
            )
            if remaining:
                unscheduled.append({
                    "title": item.title,
                    "kind": kind,
                    "due_at": item.due,
                    "minutes": remaining,
                })
    rejected = set(rejected_keys)
    visible = []
    for suggestion in suggestions:
        key = suggestion["study_plan_key"]
        if key in rejected:
            continue
        suggestion["token"] = signing.dumps(
            {
                "user": user.pk,
                "key": key,
                "kind": suggestion["kind"],
                "item": suggestion["item_id"],
                "due": suggestion["due_at"].isoformat(),
                "start": suggestion["starts_at"].isoformat(),
                "end": suggestion["ends_at"].isoformat(),
                "minutes": suggestion["minutes"],
                "reason": suggestion["reason"],
            },
            salt="edutoolshub.study-plan.v1",
            compress=True,
        )
        visible.append(suggestion)
    accepted = CalendarEvent.objects.filter(
        user=user, study_plan_key__isnull=False,
    ).select_related("planned_task", "planned_homework").order_by("starts_at", "pk")
    return visible, accepted, preferences, sorted(
        unscheduled, key=lambda item: (item["due_at"], item["title"].casefold())
    )


@login_required
def study_plan(request):
    rejected_keys = request.session.get("rejected_study_plan_keys", [])
    suggestions, accepted, preferences, unscheduled = _study_plan_context(
        request.user, rejected_keys=rejected_keys
    )
    return render(request, "dashboard/study_plan.html", {
        "suggestions": suggestions,
        "accepted_sessions": accepted,
        "preferences": preferences,
        "unscheduled": unscheduled,
    })


def _decode_study_plan_token(request):
    token = request.POST.get("suggestion", "")
    try:
        payload = signing.loads(token, salt="edutoolshub.study-plan.v1", max_age=86400)
    except signing.BadSignature as exc:
        raise ValueError("This suggestion has expired or is invalid. Generate a fresh plan.") from exc
    if not isinstance(payload, dict) or payload.get("user") != request.user.pk:
        raise ValueError("This suggestion does not belong to your account.")
    return payload


@login_required
@require_POST
def accept_study_plan_suggestion(request):
    try:
        payload = _decode_study_plan_token(request)
        if payload.get("kind") == "task":
            source = get_object_or_404(
                Todo, pk=payload.get("item"), user=request.user,
                is_archived=False, is_finished=False,
            )
            source_field = "planned_task"
            source_filter = {"planned_task": source}
        elif payload.get("kind") == "assignment":
            source = get_object_or_404(
                HomeWork, pk=payload.get("item"), user=request.user,
                is_archived=False, is_finished=False,
            )
            source_field = "planned_homework"
            source_filter = {"planned_homework": source}
        elif payload.get("kind") == "flashcard_review":
            source = None
            source_field = None
            source_filter = None
            preferences, _created = UserPreferences.objects.get_or_create(user=request.user)
            current_review_count, _review_offset = _due_flashcard_review_plan_count(
                request.user, timezone.now(), preferences,
            )
            if payload.get("item") != current_review_count or current_review_count < 1:
                raise ValueError("The due review queue changed. Generate a fresh study plan.")
        else:
            raise ValueError("This suggestion has an invalid work type.")
        if source is not None:
            if source.due is None or source.due.isoformat() != payload.get("due"):
                raise ValueError("The deadline changed. Generate a fresh plan.")
            due_at = source.due
        else:
            due_at = datetime.fromisoformat(payload["due"])
            if timezone.is_naive(due_at) or due_at <= timezone.now():
                raise ValueError("This flashcard review suggestion has expired.")
        starts_at = datetime.fromisoformat(payload["start"])
        ends_at = datetime.fromisoformat(payload["end"])
        minutes = int(payload["minutes"])
        if (
            timezone.is_naive(starts_at) or timezone.is_naive(ends_at)
            or ends_at <= starts_at or minutes < 15 or minutes > 120
            or starts_at < timezone.now() or ends_at > due_at - timedelta(hours=12)
        ):
            raise ValueError("This suggested time is no longer valid.")
        planned_total = 0
        if source_filter:
            planned_total = CalendarEvent.objects.filter(
                user=request.user, **source_filter,
            ).aggregate(total=Sum("planned_minutes"))["total"] or 0
        if source is not None and planned_total + minutes > source.estimated_minutes:
            raise ValueError("The planned effort changed. Generate a fresh plan.")
        preferences, _created = UserPreferences.objects.get_or_create(user=request.user)
        available_start = preferences.preferred_study_start or time(9, 0)
        available_end = preferences.preferred_study_end or time(17, 0)
        local_start = timezone.localtime(starts_at)
        local_end = timezone.localtime(ends_at)
        if (
            local_start.date() != local_end.date()
            or local_start.time().replace(tzinfo=None) < available_start
            or local_end.time().replace(tzinfo=None) > available_end
        ):
            raise ValueError("The suggestion falls outside your available study hours.")
        conflict_events = CalendarEvent.objects.filter(user=request.user).exclude(
            study_plan_key=payload["key"]
        )
        with timezone.override(timezone.get_current_timezone()):
            for event in conflict_events:
                if any(
                    occurrence_start < ends_at and occurrence_end > starts_at
                    for _event, occurrence_start, occurrence_end
                    in event_occurrences(event, starts_at, ends_at)
                ):
                    raise ValueError("Your calendar changed and this time now overlaps another event.")
        defaults = {
            "title": f"Study: {source.title}" if source is not None else "Flashcard review session",
            "description": payload["reason"],
            "category": "other",
            "starts_at": starts_at,
            "ends_at": ends_at,
            "planned_minutes": minutes,
        }
        if source_field:
            defaults[source_field] = source
        with transaction.atomic():
            event, created = CalendarEvent.objects.get_or_create(
                user=request.user, study_plan_key=payload["key"], defaults=defaults
            )
        if created:
            messages.success(request, "Study session added to your calendar.")
        else:
            messages.info(request, "That study session is already on your calendar.")
        rejected = request.session.get("rejected_study_plan_keys", [])
        if payload["key"] in rejected:
            request.session["rejected_study_plan_keys"] = [
                key for key in rejected if key != payload["key"]
            ]
        return redirect("study-plan")
    except (ValueError, KeyError, TypeError) as exc:
        messages.error(request, str(exc))
        return redirect("study-plan")


@login_required
@require_POST
def reject_study_plan_suggestion(request):
    try:
        payload = _decode_study_plan_token(request)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("study-plan")
    keys = request.session.get("rejected_study_plan_keys", [])
    keys = [key for key in keys if isinstance(key, str) and len(key) == 64]
    if payload.get("key") not in keys:
        keys.append(payload["key"])
    request.session["rejected_study_plan_keys"] = keys[-200:]
    messages.info(request, "Suggestion dismissed for this browser session.")
    return redirect("study-plan")


@login_required
@require_POST
def study_goal_update(request):
    goal, _created = StudyGoal.objects.get_or_create(user=request.user)
    form = StudyGoalForm(request.POST, instance=goal)
    if form.is_valid():
        form.save()
        messages.success(request, "Study goals updated.")
        return redirect("study-mode")
    messages.error(request, "Please enter valid study goals.")
    return redirect("study-mode")


@login_required
@require_POST
def study_start(request):
    form = StudySessionForm(request.POST, user=request.user)
    if not form.is_valid():
        return render(request, "dashboard/study_mode.html", {
            "active_session": StudySession.objects.filter(user=request.user, is_active=True).first(),
            "sessions": StudySession.objects.filter(user=request.user)[:20],
            "form": form,
        })
    try:
        with transaction.atomic():
            active = StudySession.objects.select_for_update().filter(
                user=request.user, is_active=True
            ).first()
            if active is None:
                session = form.save(commit=False)
                session.user = request.user
                session.save()
                messages.success(request, "Study session started.")
            else:
                messages.info(request, "You already have an active study session.")
    except IntegrityError:
        messages.info(request, "You already have an active study session.")
    return redirect("study-mode")


@login_required
@require_POST
def study_finish(request, pk):
    with transaction.atomic():
        session = get_object_or_404(
            StudySession.objects.select_for_update(), pk=pk, user=request.user, is_active=True
        )
        session.ended_at = timezone.now()
        session.is_active = False
        if session.is_paused and session.paused_at:
            session.paused_seconds += max(
                0, int((session.ended_at - session.paused_at).total_seconds())
            )
            session.paused_at = None
            session.is_paused = False
        session.save(update_fields=["ended_at", "is_active", "paused_seconds", "paused_at", "is_paused"])
    messages.success(request, "Study session saved.")
    return redirect("study-mode")


@login_required
@require_POST
def study_pause(request, pk):
    with transaction.atomic():
        session = get_object_or_404(
            StudySession.objects.select_for_update(), pk=pk, user=request.user, is_active=True
        )
        if session.is_paused:
            session.paused_seconds += max(
                0, int((timezone.now() - session.paused_at).total_seconds())
            )
            session.paused_at = None
            session.is_paused = False
            message = "Study session resumed."
        else:
            session.paused_at = timezone.now()
            session.is_paused = True
            message = "Study session paused."
        session.save(update_fields=["paused_at", "paused_seconds", "is_paused"])
    messages.success(request, message)
    return redirect("study-mode")


@login_required
def global_search(request):
    query = request.GET.get("q", "").strip()
    results = {"tasks": [], "homework": [], "notes": [], "resources": [], "events": []}
    error = ""
    if len(query) > 200:
        error = "Search terms must be 200 characters or fewer."
    elif query:
        if request.session.get("recent_global_search_user_id") != request.user.pk:
            recent_searches = []
        else:
            stored = request.session.get("recent_global_searches", [])
            recent_searches = stored if isinstance(stored, list) else []
        recent_searches = [
            value for value in recent_searches
            if isinstance(value, str) and value.strip()
            and value.strip().casefold() != query.casefold()
        ]
        recent_searches.insert(0, query)
        request.session["recent_global_search_user_id"] = request.user.pk
        request.session["recent_global_searches"] = recent_searches[:8]
        search_categories = {
            "tasks": (Todo.objects.filter(user=request.user, is_archived=False),
                      ("title", "description", "category", "tags"), ("is_finished", "due", "pk")),
            "homework": (HomeWork.objects.filter(user=request.user),
                         ("title", "description", "subject", "course", "notes"), ("is_finished", "due", "pk")),
            "notes": (Notes.objects.filter(user=request.user, is_archived=False),
                      ("title", "description", "category", "tags"), ("-is_pinned", "-updated_at", "-pk")),
            "resources": (SavedResource.objects.filter(user=request.user),
                          ("title", "description", "collection", "provider", "url"), ("-created_at", "-pk")),
            "events": (CalendarEvent.objects.filter(user=request.user),
                       ("title", "description", "category"), ("starts_at", "pk")),
        }
        results = {}
        for category, (owned_queryset, fields, ordering) in search_categories.items():
            exact_matches = list(filter_all_tokens(owned_queryset, query, fields).order_by(*ordering)[:10])
            results[category] = exact_matches or fuzzy_search(
                owned_queryset, query, fields, ordering,
            )
    return render(request, "dashboard/global_search.html", {
        "query": query, "results": results, "search_error": error,
    })
