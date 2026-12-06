from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.db import models, transaction
from django.db.models import F, Q
from django.db.models.signals import post_delete
from django.utils import timezone

PRIORITY_CHOICES = [
    (1, "Low"),
    (2, "Medium"),
    (3, "High"),
    (4, "Urgent"),
]

RECURRENCE_CHOICES = [
    ("none", "Does not repeat"),
    ("daily", "Daily"),
    ("weekly", "Weekly"),
    ("monthly", "Monthly"),
]

TASK_STATUS_CHOICES = [
    ("todo", "To do"),
    ("in_progress", "In progress"),
    ("blocked", "Blocked"),
    ("done", "Done"),
]

MASTERY_CHOICES = [
    (0, "Not rated"),
    (1, "1 — Need a lot of review"),
    (2, "2 — Need more review"),
    (3, "3 — Somewhat confident"),
    (4, "4 — Confident"),
    (5, "5 — Very confident"),
]


class NoteFolder(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="note_folders")
    name = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [models.UniqueConstraint(fields=["user", "name"], name="dashboard_note_folder_unique")]

    def clean(self):
        super().clean()
        self.name = (self.name or "").strip()
        if not self.name:
            raise ValidationError({"name": "Folder name is required."})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class Notes(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    title = models.CharField(max_length=200)
    description = models.TextField()
    category = models.CharField(max_length=80, blank=True, default="")
    tags = models.CharField(max_length=250, blank=True, default="")
    folder = models.ForeignKey("NoteFolder", null=True, blank=True, on_delete=models.SET_NULL, related_name="notes")
    is_pinned = models.BooleanField(default=False)
    is_favorite = models.BooleanField(default=False)
    is_archived = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Note"
        verbose_name_plural = "Notes"
        indexes = [
            models.Index(fields=["user"], name="dashboard_notes_user_idx"),
            models.Index(fields=["user", "is_archived", "is_pinned"], name="dashboard_note_state_idx"),
            models.Index(fields=["user", "is_archived", "is_favorite"], name="dashboard_note_favorite_idx"),
        ]

    def clean(self):
        super().clean()
        self.category = (self.category or "").strip()[:80]
        normalized_tags = []
        seen_tag_keys = set()
        for raw_tag in (self.tags or "").split(","):
            tag = raw_tag.strip()[:40]
            tag_key = tag.casefold()
            if tag and tag_key not in seen_tag_keys:
                normalized_tags.append(tag)
                seen_tag_keys.add(tag_key)
        if len(normalized_tags) > 10:
            raise ValidationError({"tags": "Use no more than 10 tags."})
        self.tags = ", ".join(normalized_tags)
        if self.folder_id and self.user_id and self.folder.user_id != self.user_id:
            raise ValidationError({"folder": "Choose a folder owned by your account."})

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            kwargs["update_fields"] = set(update_fields) | {"category", "tags"}
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.title


class PrivateNoteStorage(FileSystemStorage):
    def __init__(self, *args, **kwargs):
        # Do not freeze PRIVATE_MEDIA_ROOT when this module is imported.
        kwargs.pop("location", None)
        super().__init__(*args, location=None, **kwargs)

    @property
    def location(self):
        return str(Path(settings.PRIVATE_MEDIA_ROOT).resolve())

    @location.setter
    def location(self, value):
        # Django initializes storage during model import; resolve the configured
        # private root dynamically so test/deployment overrides are respected.
        self._location = value


def note_attachment_upload_path(instance, filename):
    extension = Path(filename).suffix.lower()
    return f"notes/{instance.note.user_id}/{instance.note_id}/{uuid4().hex}{extension}"


def homework_attachment_upload_path(instance, filename):
    extension = Path(filename).suffix.lower()
    return f"homework/{instance.homework.user_id}/{instance.homework_id}/{uuid4().hex}{extension}"


private_note_storage = PrivateNoteStorage(base_url="/_private_files/")


class NoteAttachment(models.Model):
    note = models.ForeignKey(Notes, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to=note_attachment_upload_path, storage=private_note_storage)
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=80)
    size = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        indexes = [models.Index(fields=["note", "created_at"], name="dashboard_note_file_idx")]


class HomeworkAttachment(models.Model):
    homework = models.ForeignKey("HomeWork", on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to=homework_attachment_upload_path, storage=private_note_storage)
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=80)
    size = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        indexes = [models.Index(fields=["homework", "created_at"], name="dashboard_hw_file_idx")]


def _delete_private_attachment_file(sender, instance, **kwargs):
    stored_filename = instance.file.name
    storage_backend = instance.file.storage
    if stored_filename:
        transaction.on_commit(lambda: storage_backend.delete(stored_filename))


post_delete.connect(_delete_private_attachment_file, sender=NoteAttachment, dispatch_uid="delete_private_note_attachment")
post_delete.connect(_delete_private_attachment_file, sender=HomeworkAttachment, dispatch_uid="delete_private_homework_attachment")


class NoteRevision(models.Model):
    note = models.ForeignKey(Notes, on_delete=models.CASCADE, related_name="revisions")
    title = models.CharField(max_length=200)
    description = models.TextField()
    category = models.CharField(max_length=80, blank=True, default="")
    tags = models.CharField(max_length=250, blank=True, default="")
    folder_name = models.CharField(max_length=80, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["note", "created_at"], name="dashboard_revision_note_idx")]


class NoteLink(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="note_links")
    source = models.ForeignKey(Notes, on_delete=models.CASCADE, related_name="outgoing_links")
    target = models.ForeignKey(Notes, on_delete=models.CASCADE, related_name="incoming_links")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["source", "target"], name="dashboard_note_link_unique"),
            models.CheckConstraint(condition=~Q(source=F("target")), name="dashboard_note_link_not_self"),
        ]
        indexes = [models.Index(fields=["user", "source"], name="dashboard_note_link_src_idx")]

    def clean(self):
        super().clean()
        if self.source_id == self.target_id:
            raise ValidationError("A note cannot link to itself.")
        if self.source_id and self.target_id and self.source.user_id != self.target.user_id:
            raise ValidationError("Linked notes must have the same owner.")
        if self.user_id and self.source_id and self.source.user_id != self.user_id:
            raise ValidationError("The note link user must own the source note.")

    def save(self, *args, **kwargs):
        if self.source_id:
            self.user_id = self.source.user_id
        self.full_clean()
        return super().save(*args, **kwargs)


class HomeWork(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    subject = models.CharField(max_length=50)
    course = models.CharField(max_length=80, blank=True, default="")
    title = models.CharField(max_length=100)
    description = models.TextField()
    notes = models.TextField(blank=True, default="")
    due = models.DateTimeField()
    priority = models.PositiveSmallIntegerField(choices=PRIORITY_CHOICES, default=2)
    estimated_minutes = models.PositiveIntegerField(default=15)
    mastery_rating = models.PositiveSmallIntegerField(
        choices=MASTERY_CHOICES,
        default=0,
        help_text="Your subjective self-assessment, not a measured performance score.",
    )
    recurrence = models.CharField(max_length=10, choices=RECURRENCE_CHOICES, default="none")
    recurrence_source = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="generated_occurrence",
    )
    is_finished = models.BooleanField(default=False)
    is_archived = models.BooleanField(default=False)

    class Meta:
        indexes = [
            models.Index(fields=["user", "due"], name="dashboard_hw_user_due_idx"),
            models.Index(
                fields=["user", "is_finished", "due"],
                name="dashboard_hw_user_done_due_idx",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(recurrence__in=["none", "daily", "weekly", "monthly"])
                & (Q(recurrence="none") | Q(due__isnull=False)),
                name="dashboard_hw_recurrence_due",
            ),
            models.CheckConstraint(
                condition=Q(mastery_rating__gte=0, mastery_rating__lte=5),
                name="dashboard_hw_mastery_rating_range",
            ),
        ]

    def __str__(self):
        return self.title


class Todo(models.Model):
    STATUS_CHOICES = TASK_STATUS_CHOICES
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    title = models.CharField(max_length=100)
    description = models.TextField(blank=True, default="")
    notes = models.TextField(blank=True, default="")
    category = models.CharField(max_length=80, blank=True, default="")
    tags = models.CharField(max_length=250, blank=True, default="")
    due = models.DateTimeField(null=True, blank=True)
    recurrence = models.CharField(
        max_length=10, choices=RECURRENCE_CHOICES, default="none"
    )
    recurrence_source = models.OneToOneField(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="generated_occurrence",
    )
    priority = models.PositiveSmallIntegerField(choices=PRIORITY_CHOICES, default=2)
    estimated_minutes = models.PositiveIntegerField(default=15)
    mastery_rating = models.PositiveSmallIntegerField(
        choices=MASTERY_CHOICES,
        default=0,
        help_text="Your subjective self-assessment, not a measured performance score.",
    )
    position = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="todo")
    is_finished = models.BooleanField(default=False)
    is_archived = models.BooleanField(default=False)

    class Meta:
        indexes = [
            models.Index(fields=["user", "is_finished"], name="dashboard_todo_user_done_idx"),
            models.Index(
                fields=["user", "is_archived", "is_finished"],
                name="dashboard_todo_archive_idx",
            ),
            models.Index(
                fields=["user", "category"], name="dashboard_todo_category_idx"
            ),
            models.Index(fields=["user", "is_archived", "position"], name="dashboard_todo_position_idx"),
            models.Index(
                fields=["user", "is_archived", "is_finished", "due"],
                name="dashboard_todo_due_plan_idx",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(recurrence__in=["none", "daily", "weekly", "monthly"])
                & (Q(recurrence="none") | Q(due__isnull=False)),
                name="dashboard_todo_recurrence_due",
            ),
            models.CheckConstraint(
                condition=Q(mastery_rating__gte=0, mastery_rating__lte=5),
                name="dashboard_todo_mastery_rating_range",
            ),
        ]

    def clean(self):
        super().clean()
        if self.recurrence != "none" and self.due is None:
            raise ValidationError({"due": "A recurring task needs a due date."})

    def save(self, *args, **kwargs):
        if self.is_finished or self.status == "done":
            self.is_finished = True
            self.status = "done"
        else:
            self.is_finished = False
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and {"is_finished", "status"} & set(update_fields):
            kwargs["update_fields"] = set(update_fields) | {"is_finished", "status"}
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.title


class TodoSubtask(models.Model):
    todo = models.ForeignKey(
        Todo, on_delete=models.CASCADE, related_name="subtasks"
    )
    title = models.CharField(max_length=200)
    is_finished = models.BooleanField(default=False)
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["position", "pk"]
        indexes = [
            models.Index(fields=["todo", "position"], name="dashboard_subtask_order_idx")
        ]

    def __str__(self):
        return self.title


class TodoDependency(models.Model):
    todo = models.ForeignKey(
        Todo, on_delete=models.CASCADE, related_name="dependencies"
    )
    prerequisite = models.ForeignKey(
        Todo, on_delete=models.CASCADE, related_name="dependent_tasks"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["todo", "prerequisite"], name="dashboard_todo_dependency_unique"
            ),
            models.CheckConstraint(
                condition=~Q(todo=F("prerequisite")),
                name="dashboard_todo_dependency_not_self",
            ),
        ]
        indexes = [
            models.Index(
                fields=["prerequisite", "todo"], name="dashboard_dep_reverse_idx"
            )
        ]


class HomeworkStep(models.Model):
    homework = models.ForeignKey(
        HomeWork, on_delete=models.CASCADE, related_name="steps"
    )
    title = models.CharField(max_length=200)
    is_finished = models.BooleanField(default=False)
    position = models.PositiveIntegerField(default=0)
    generated_todo = models.OneToOneField(
        Todo,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="homework_requirement",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["position", "pk"]
        indexes = [
            models.Index(fields=["homework", "position"], name="dashboard_hw_step_order_idx")
        ]

    def __str__(self):
        return self.title


def default_dashboard_sections():
    return [
        "workload", "study_history", "today_tasks", "overdue_homework",
        "upcoming_homework", "recent_notes", "recent_resources",
    ]


class UserPreferences(models.Model):
    DASHBOARD_SECTIONS = [
        ("workload", "Weekly workload"),
        ("study_history", "Four-week study activity"),
        ("today_tasks", "Today's tasks"),
        ("overdue_homework", "Overdue homework"),
        ("upcoming_homework", "Upcoming homework"),
        ("recent_notes", "Recently edited notes"),
        ("recent_resources", "Recently opened resources"),
    ]
    ACADEMIC_LEVEL_CHOICES = [
        ("", "Not set"),
        ("school", "School"),
        ("college", "College"),
        ("university", "University"),
        ("other", "Other"),
    ]
    THEME_CHOICES = [
        ("system", "System"),
        ("light", "Light"),
        ("dark", "Dark"),
    ]

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="preferences"
    )
    timezone = models.CharField(max_length=64, default="UTC")
    theme = models.CharField(max_length=10, choices=THEME_CHOICES, default="system")
    task_reminders = models.BooleanField(default=True)
    homework_reminders = models.BooleanField(default=True)
    exam_reminders = models.BooleanField(default=True)
    calendar_event_reminders = models.BooleanField(default=True)
    study_reminders = models.BooleanField(default=False)
    daily_summary = models.BooleanField(default=False)
    weekly_summary = models.BooleanField(default=False)
    dashboard_sections = models.JSONField(default=default_dashboard_sections)
    reminder_minutes = models.PositiveSmallIntegerField(default=60)
    daily_review_target = models.PositiveSmallIntegerField(default=100)
    daily_new_card_target = models.PositiveSmallIntegerField(default=20)
    flashcard_max_interval_days = models.PositiveSmallIntegerField(default=3650)
    flashcard_scheduler = models.CharField(
        max_length=8, choices=[("sm2", "SM-2"), ("fsrs", "FSRS")], default="sm2"
    )
    flashcard_desired_retention = models.DecimalField(
        max_digits=3, decimal_places=2, default="0.90"
    )
    flashcard_learning_steps = models.CharField(max_length=120, default="1m, 10m")
    flashcard_relearning_steps = models.CharField(max_length=120, default="10m")
    academic_level = models.CharField(max_length=20, choices=ACADEMIC_LEVEL_CHOICES, blank=True, default="")
    subjects = models.CharField(max_length=500, blank=True, default="")
    preferred_study_start = models.TimeField(null=True, blank=True)
    preferred_study_end = models.TimeField(null=True, blank=True)
    onboarding_complete = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=models.Q(flashcard_max_interval_days__gte=1, flashcard_max_interval_days__lte=3650),
            name="dashboard_pref_card_interval_range",
        )]

    def __str__(self):
        return f"Preferences for {self.user.get_username()}"

    def clean(self):
        super().clean()
        allowed_dashboard_sections = set(dict(self.DASHBOARD_SECTIONS))
        if (
            not isinstance(self.dashboard_sections, list)
            or any(
                not isinstance(section, str) or section not in allowed_dashboard_sections
                for section in self.dashboard_sections
            )
            or len(set(self.dashboard_sections)) != len(self.dashboard_sections)
        ):
            raise ValidationError({"dashboard_sections": "Choose valid dashboard sections."})
        if self.flashcard_scheduler not in {"sm2", "fsrs"}:
            raise ValidationError({"flashcard_scheduler": "Choose SM-2 or FSRS."})
        if not Decimal("0.70") <= self.flashcard_desired_retention <= Decimal("0.97"):
            raise ValidationError({"flashcard_desired_retention": "Desired retention must be from 0.70 to 0.97."})
        from .spaced_repetition import parse_learning_steps
        for field in ("flashcard_learning_steps", "flashcard_relearning_steps"):
            try:
                parse_learning_steps(getattr(self, field))
            except ValueError as exc:
                raise ValidationError({field: str(exc)}) from exc


class AIRequestBucket(models.Model):
    WINDOW_CHOICES = [("minute", "Minute"), ("day", "Day")]

    scope_hash = models.CharField(max_length=64)
    window = models.CharField(max_length=8, choices=WINDOW_CHOICES)
    window_start = models.DateTimeField()
    request_count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["scope_hash", "window", "window_start"],
            name="dashboard_ai_bucket_unique",
        )]
        indexes = [models.Index(
            fields=["window", "window_start"], name="dashboard_ai_bucket_exp_idx",
        )]


class AIStudyJob(models.Model):
    RESPONSE_STYLE_CHOICES = [
        ("clear", "Clear explanation"),
        ("step_by_step", "Step-by-step hints"),
        ("worked_example", "Worked example"),
        ("summarize_note", "Summarize selected note"),
        ("key_concepts", "Extract key concepts"),
        ("flashcard_draft", "Generate draft flashcards"),
        ("quiz_draft", "Generate draft quiz questions"),
    ]
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("processing", "Processing"),
        ("complete", "Complete"),
        ("failed", "Failed"),
    ]
    FAILURE_CHOICES = [
        ("", "None"),
        ("provider_unavailable", "Provider unavailable"),
        ("worker_interrupted", "Worker interrupted"),
        ("archived_request", "Archived request requires resubmission"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="ai_study_jobs")
    question = models.CharField(max_length=2000)
    context_note = models.ForeignKey(
        Notes, null=True, blank=True, on_delete=models.SET_NULL, related_name="ai_tutor_jobs",
    )
    context_title = models.CharField(max_length=200, blank=True, default="")
    context_text = models.CharField(max_length=12000, blank=True, default="")
    response_style = models.CharField(max_length=20, choices=RESPONSE_STYLE_CHOICES, default="clear")
    answer = models.TextField(blank=True, default="")
    answer_citations = models.JSONField(default=list, blank=True)
    approved_draft_indices = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="pending")
    failure_code = models.CharField(max_length=32, choices=FAILURE_CHOICES, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["status", "created_at"], name="dashboard_ai_job_queue_idx"),
            models.Index(fields=["user", "created_at"], name="dashboard_ai_job_user_idx"),
        ]


class DataImportConfirmation(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="data_import_confirmations")
    nonce = models.UUIDField(default=uuid4, unique=True, editable=False)
    archive_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["user", "expires_at"], name="dash_import_user_exp_idx")]


class StudySession(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="study_sessions")
    task = models.ForeignKey(
        Todo, null=True, blank=True, on_delete=models.SET_NULL, related_name="study_sessions"
    )
    subject = models.CharField(max_length=80, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    started_at = models.DateTimeField(default=timezone.now)
    ended_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    is_paused = models.BooleanField(default=False)
    paused_at = models.DateTimeField(null=True, blank=True)
    paused_seconds = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-started_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["user"], condition=Q(is_active=True), name="dashboard_one_active_study_session"
            ),
            models.CheckConstraint(
                condition=Q(is_active=True, ended_at__isnull=True)
                | Q(is_active=False, ended_at__isnull=False),
                name="dashboard_study_session_end_state",
            ),
        ]
        indexes = [models.Index(fields=["user", "started_at"], name="dashboard_study_user_start_idx")]

    def __str__(self):
        return f"{self.subject or 'Study'} session for {self.user.get_username()}"

    @property
    def duration_minutes(self):
        return self.duration_seconds // 60

    @property
    def duration_seconds(self):
        end_datetime = self.ended_at or (
            self.paused_at if self.is_paused else timezone.now()
        )
        elapsed_seconds = int((end_datetime - self.started_at).total_seconds())
        return max(0, elapsed_seconds - self.paused_seconds)


class SavedResource(models.Model):
    PROVIDER_CHOICES = [
        ("wikipedia", "Wikipedia"),
        ("dictionary", "Dictionary"),
        ("books", "Google Books"),
        ("youtube", "YouTube"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="saved_resources")
    provider = models.CharField(max_length=20, choices=PROVIDER_CHOICES)
    title = models.CharField(max_length=300)
    url = models.URLField(max_length=1000)
    description = models.TextField(blank=True, default="")
    collection = models.CharField(max_length=80, blank=True, default="")
    is_favorite = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    last_accessed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["user", "url"], name="dashboard_saved_resource_unique")
        ]
        indexes = [
            models.Index(fields=["user", "collection"], name="dashboard_res_collection_idx"),
            models.Index(fields=["user", "last_accessed_at"], name="dashboard_res_access_idx"),
        ]


class CalendarEvent(models.Model):
    CATEGORY_CHOICES = [
        ("class", "Class"),
        ("exam", "Exam"),
        ("assignment", "Assignment"),
        ("personal", "Personal"),
        ("other", "Other"),
    ]
    RECURRENCE_CHOICES = [
        ("none", "Does not repeat"),
        ("weekly", "Weekly"),
        ("monthly", "Monthly"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="calendar_events")
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default="other")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    is_all_day = models.BooleanField(default=False)
    recurrence = models.CharField(max_length=10, choices=RECURRENCE_CHOICES, default="none")
    study_plan_key = models.CharField(max_length=64, null=True, blank=True, unique=True, editable=False)
    planned_task = models.ForeignKey(
        Todo, null=True, blank=True, on_delete=models.SET_NULL, related_name="planned_study_events"
    )
    planned_homework = models.ForeignKey(
        HomeWork, null=True, blank=True, on_delete=models.SET_NULL, related_name="planned_study_events"
    )
    planned_minutes = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["starts_at", "pk"]
        indexes = [
            models.Index(fields=["user", "starts_at"], name="dashboard_event_user_start_idx")
        ]
        constraints = [
            models.CheckConstraint(condition=Q(ends_at__gt=F("starts_at")), name="dashboard_event_end_after_start"),
            models.CheckConstraint(
                condition=(
                    Q(study_plan_key__isnull=True, planned_minutes=0, planned_task__isnull=True, planned_homework__isnull=True)
                    | (Q(study_plan_key__isnull=False, planned_minutes__gt=0)
                       & (Q(planned_task__isnull=True, planned_homework__isnull=True)
                          | Q(planned_task__isnull=False, planned_homework__isnull=True)
                          | Q(planned_task__isnull=True, planned_homework__isnull=False)))
                ),
                name="dashboard_event_study_plan_metadata",
            ),
        ]

    def clean(self):
        super().clean()
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValidationError({"ends_at": "The event end must be after its start."})
        if self.planned_task_id and self.planned_task.user_id != self.user_id:
            raise ValidationError({"planned_task": "The planned task must belong to this account."})
        if self.planned_homework_id and self.planned_homework.user_id != self.user_id:
            raise ValidationError({"planned_homework": "The planned assignment must belong to this account."})


class StudyGoal(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="study_goal")
    daily_minutes = models.PositiveSmallIntegerField(default=60)
    weekly_minutes = models.PositiveSmallIntegerField(default=300)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        super().clean()
        if not 1 <= self.daily_minutes <= 1440:
            raise ValidationError({"daily_minutes": "Daily goal must be between 1 and 1440 minutes."})
        if not 1 <= self.weekly_minutes <= 10080:
            raise ValidationError({"weekly_minutes": "Weekly goal must be between 1 and 10080 minutes."})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class Notification(models.Model):
    KIND_CHOICES = [
        ("task", "Task reminder"),
        ("homework", "Assignment reminder"),
        ("exam", "Exam reminder"),
        ("event", "Calendar event reminder"),
        ("study", "Study reminder"),
        ("overdue", "Overdue notice"),
        ("summary", "Study summary"),
    ]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notifications")
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    message = models.CharField(max_length=300)
    source_key = models.CharField(max_length=150)
    scheduled_for = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["user", "source_key"], name="dashboard_notification_source_unique")
        ]
        indexes = [models.Index(fields=["user", "read_at", "created_at"], name="dashboard_notif_user_idx")]


class Flashcard(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="flashcards")
    question = models.TextField(max_length=2000)
    answer = models.TextField(max_length=4000)
    subject = models.CharField(max_length=80, blank=True, default="")
    source_note = models.ForeignKey(
        Notes, null=True, blank=True, on_delete=models.SET_NULL, related_name="flashcards"
    )
    generated_by_ai = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    due_at = models.DateTimeField(default=timezone.now)
    interval_days = models.PositiveSmallIntegerField(default=0)
    ease_factor = models.PositiveSmallIntegerField(default=250)
    repetitions = models.PositiveSmallIntegerField(default=0)
    fsrs_state = models.JSONField(null=True, blank=True, default=None)
    fsrs_history_start_at = models.DateTimeField(null=True, blank=True)
    is_suspended = models.BooleanField(default=False)
    is_archived = models.BooleanField(default=False)
    buried_until = models.DateTimeField(null=True, blank=True)

    def clean(self):
        super().clean()
        from .flashcard_cloze import CLOZE_VALIDATION_MESSAGE, has_cloze_markup, validate_cloze_markup

        if has_cloze_markup(self.question) and not validate_cloze_markup(self.question):
            raise ValidationError({"question": CLOZE_VALIDATION_MESSAGE})
        if self.fsrs_state is not None:
            try:
                import json
                from fsrs import Card

                if not isinstance(self.fsrs_state, dict):
                    raise ValueError("FSRS state must be an object.")
                Card.from_json(json.dumps(self.fsrs_state))
            except (ImportError, TypeError, ValueError, KeyError) as exc:
                raise ValidationError({"fsrs_state": "Stored FSRS state is invalid."}) from exc

    class Meta:
        ordering = ["due_at", "pk"]
        indexes = [models.Index(fields=["user", "is_archived", "is_suspended", "due_at"], name="dashboard_card_due_idx")]


class FlashcardReview(models.Model):
    RATING_CHOICES = [("again", "Again"), ("hard", "Hard"), ("good", "Good"), ("easy", "Easy")]
    card = models.ForeignKey(Flashcard, on_delete=models.CASCADE, related_name="reviews")
    rating = models.CharField(max_length=8, choices=RATING_CHOICES)
    reviewed_at = models.DateTimeField(default=timezone.now)
    scheduler_version = models.CharField(max_length=30, default="edutoolshub-sm2-v1")
    submission_key = models.CharField(max_length=64)

    class Meta:
        ordering = ["-reviewed_at", "-pk"]
        constraints = [models.UniqueConstraint(fields=["card", "submission_key"], name="dashboard_card_review_once")]
        indexes = [models.Index(fields=["card", "reviewed_at"], name="dashboard_card_review_time_idx")]


class PracticeQuiz(models.Model):
    DIFFICULTY_CHOICES = [
        ("unspecified", "Not specified"),
        ("easy", "Easy"),
        ("medium", "Medium"),
        ("hard", "Hard"),
    ]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="practice_quizzes")
    title = models.CharField(max_length=160)
    source_note = models.ForeignKey(Notes, null=True, blank=True, on_delete=models.SET_NULL, related_name="practice_quizzes")
    difficulty = models.CharField(max_length=16, choices=DIFFICULTY_CHOICES, default="unspecified")
    time_limit_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    show_answers_on_results = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def clean(self):
        super().clean()
        if self.time_limit_minutes is not None and not 1 <= self.time_limit_minutes <= 180:
            raise ValidationError({"time_limit_minutes": "Choose a timer from 1 to 180 minutes."})

    class Meta:
        ordering = ["-created_at", "-pk"]


class PracticeQuestion(models.Model):
    FILL_IN_BLANK_MARKER = "____"
    QUESTION_TYPE_CHOICES = [
        ("multiple_choice", "Multiple choice"),
        ("multiple_select", "Multiple select"),
        ("true_false", "True or false"),
        ("short_answer", "Short answer"),
        ("fill_in_blank", "Fill in the blank"),
    ]
    quiz = models.ForeignKey(PracticeQuiz, on_delete=models.CASCADE, related_name="questions")
    prompt = models.CharField(max_length=1000)
    question_type = models.CharField(max_length=20, choices=QUESTION_TYPE_CHOICES, default="multiple_choice")
    choices = models.JSONField()
    correct_index = models.PositiveSmallIntegerField()
    correct_indices = models.JSONField(blank=True, default=None, null=True)
    distractor_explanations = models.JSONField(blank=True, default=list)
    explanation = models.TextField(max_length=2000, blank=True, default="")

    def clean(self):
        super().clean()
        if self.question_type == "fill_in_blank" and self.FILL_IN_BLANK_MARKER not in self.prompt:
            raise ValidationError({"prompt": "Include ____ where the learner should fill in the missing answer."})
        is_text_answer = self.question_type in {"short_answer", "fill_in_blank"}
        minimum_choice_count = 1 if is_text_answer else 2
        if not isinstance(self.choices, list) or not minimum_choice_count <= len(self.choices) <= 6:
            raise ValidationError({"choices": "A text-answer question needs 1 to 6 accepted answers; other questions need 2 to 6 choices."})
        if any(not isinstance(choice, str) or not choice.strip() for choice in self.choices):
            raise ValidationError({"choices": "Answer choices must be non-empty text."})
        if len({choice.strip().casefold() for choice in self.choices}) != len(self.choices):
            raise ValidationError({"choices": "Answer choices must be distinct."})
        distractor_explanations = self.distractor_explanations
        if (
            not isinstance(distractor_explanations, list)
            or any(
                not isinstance(explanation, str) or len(explanation) > 2000
                for explanation in distractor_explanations
            )
            or (distractor_explanations and len(distractor_explanations) != len(self.choices))
        ):
            raise ValidationError({"distractor_explanations": "Enter one explanation per choice, up to 2,000 characters each."})
        if self.question_type != "multiple_choice" and any(distractor_explanations):
            raise ValidationError({"distractor_explanations": "Per-choice distractor explanations are currently for multiple-choice questions."})
        if self.correct_index >= len(self.choices):
            raise ValidationError({"correct_index": "Correct answer must point to a listed choice."})
        if is_text_answer and self.correct_index != 0:
            raise ValidationError({"correct_index": "Text-answer questions use the first accepted answer as the displayed answer."})
        if self.question_type == "multiple_select":
            if (not isinstance(self.correct_indices, list) or not self.correct_indices
                    or any(
                        type(index) is not int or index < 0 or index >= len(self.choices)
                        for index in self.correct_indices
                    )
                    or len(set(self.correct_indices)) != len(self.correct_indices)):
                raise ValidationError({"correct_indices": "Select one or more distinct correct choices."})
            if self.correct_index != min(self.correct_indices):
                raise ValidationError({"correct_index": "The legacy correct index must match the first correct choice."})
        elif self.correct_indices is not None:
            raise ValidationError({"correct_indices": "Correct choice lists are only used for multiple-select questions."})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class QuizAttempt(models.Model):
    quiz = models.ForeignKey(PracticeQuiz, on_delete=models.CASCADE, related_name="attempts")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="quiz_attempts")
    answers = models.JSONField(default=dict)
    score = models.PositiveSmallIntegerField()
    question_count = models.PositiveSmallIntegerField()
    submission_key = models.CharField(max_length=32)
    submitted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-submitted_at", "-pk"]
        constraints = [models.UniqueConstraint(fields=["quiz", "user", "submission_key"], name="dashboard_quiz_attempt_once")]
        indexes = [models.Index(fields=["user", "submitted_at"], name="dashboard_quiz_attempt_idx")]

    def clean(self):
        super().clean()
        if self.quiz_id and self.user_id and self.quiz.user_id != self.user_id:
            raise ValidationError("Quiz attempt user must own the quiz.")

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)
