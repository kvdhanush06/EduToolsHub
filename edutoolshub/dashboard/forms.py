from datetime import datetime
from decimal import Decimal
from pathlib import Path

from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from django.utils import timezone

from .models import (
    AIStudyJob,
    CalendarEvent,
    Flashcard,
    HomeWork,
    HomeworkStep,
    NoteFolder,
    Notes,
    PracticeQuestion,
    PracticeQuiz,
    StudyGoal,
    StudySession,
    Todo,
    TodoSubtask,
    UserPreferences,
)


class PracticeQuizForm(forms.Form):
    TIMER_CHOICES = [("", "No timer")] + [
        (str(minutes), f"{minutes} minutes")
        for minutes in (5, 10, 15, 20, 30, 45, 60, 90, 120, 180)
    ]
    question_format = forms.ChoiceField(
        choices=[
            ("multiple_choice", "Multiple choice"),
            ("multiple_select", "Multiple select"),
            ("true_false", "True or false"),
            ("short_answer", "Short answer"),
            ("fill_in_blank", "Fill in the blank"),
        ],
        initial="multiple_choice", required=False,
    )
    title = forms.CharField(max_length=160)
    source_note = forms.ModelChoiceField(queryset=Notes.objects.none(), required=False)
    difficulty = forms.ChoiceField(choices=PracticeQuiz.DIFFICULTY_CHOICES, initial="unspecified")
    time_limit_minutes = forms.ChoiceField(choices=TIMER_CHOICES, required=False, initial="")
    show_answers_on_results = forms.BooleanField(
        required=False, initial=True, label="Show correct answers and explanations after submission",
    )
    prompt = forms.CharField(max_length=1000, help_text="For fill-in-the-blank, include ____ where the missing answer belongs.", widget=forms.Textarea(attrs={"rows": 2}))
    choices = forms.CharField(max_length=1000, required=False, label="Choices or accepted answers", help_text="Multiple choice or multiple select: enter 2–6 choices, one per line. Short answer or fill-in-the-blank: enter 1–6 accepted answers, one per line. True or false: leave blank.", widget=forms.Textarea(attrs={"rows": 4}))
    correct_index = forms.IntegerField(min_value=1, required=False, help_text="For multiple choice, number the correct choice from 1. Multiple select uses the separate list field.")
    correct_indices = forms.CharField(max_length=30, required=False, label="Correct choice numbers (multiple select)", help_text="Enter the 1-based position of each correct choice, separated by commas (for example, 1, 3).")
    distractor_explanations = forms.CharField(
        max_length=12000, required=False,
        help_text="Optional for multiple choice: enter one explanation per choice in the same order, one per line. Leave the correct choice's line blank.",
        widget=forms.Textarea(attrs={"rows": 4}),
    )
    explanation = forms.CharField(max_length=2000, required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        if "source_note" in self.fields:
            self.fields["source_note"].queryset = Notes.objects.filter(user=user, is_archived=False).order_by("title", "pk")

    def clean_choices(self):
        question_format = self.data.get("question_format") or "multiple_choice"
        if question_format == "true_false":
            return ["True", "False"]
        choices = [
            line.strip()
            for line in self.cleaned_data["choices"].splitlines()
            if line.strip()
        ]
        minimum_choice_count = 1 if question_format in {"short_answer", "fill_in_blank"} else 2
        if (
            not minimum_choice_count <= len(choices) <= 6
            or len({choice.casefold() for choice in choices}) != len(choices)
        ):
            raise forms.ValidationError("Enter 1–6 distinct accepted answers for text-answer formats, or 2–6 distinct choices for selection formats.")
        return choices

    def clean_time_limit_minutes(self):
        value = self.cleaned_data["time_limit_minutes"]
        return int(value) if value else None

    def clean(self):
        cleaned = super().clean()
        choices = cleaned.get("choices")
        correct_index = cleaned.get("correct_index")
        question_format = cleaned.get("question_format") or "multiple_choice"
        cleaned["question_format"] = question_format
        distractor_text = cleaned.get("distractor_explanations", "")
        if distractor_text.strip():
            explanation_lines = [line.strip() for line in distractor_text.splitlines()]
            if question_format != "multiple_choice":
                self.add_error("distractor_explanations", "Per-choice distractor explanations are for multiple-choice questions.")
            elif choices is None or len(explanation_lines) != len(choices):
                self.add_error("distractor_explanations", "Enter one explanation line for every choice; leave the correct choice blank.")
            else:
                cleaned["distractor_explanations"] = explanation_lines
        else:
            cleaned["distractor_explanations"] = []
        if (question_format == "fill_in_blank" and cleaned.get("prompt") is not None
                and PracticeQuestion.FILL_IN_BLANK_MARKER not in cleaned["prompt"]):
            self.add_error("prompt", "Include ____ where the learner should fill in the missing answer.")
        if question_format == "multiple_select":
            correct_choice_numbers = cleaned.get("correct_indices", "").replace(",", " ").split()
            if not correct_choice_numbers or any(
                not number.isdecimal() for number in correct_choice_numbers
            ):
                self.add_error("correct_indices", "List one or more correct choice numbers, such as 1, 3.")
            else:
                correct_choice_indices = [int(number) - 1 for number in correct_choice_numbers]
                if (
                    len(correct_choice_indices) != len(set(correct_choice_indices))
                    or choices is None
                    or any(index not in range(len(choices)) for index in correct_choice_indices)
                ):
                    self.add_error("correct_indices", "Use distinct choice numbers within the listed choices.")
                else:
                    cleaned["correct_indices"] = correct_choice_indices
                    cleaned["correct_index"] = min(correct_choice_indices) + 1
        elif question_format in {"short_answer", "fill_in_blank", "true_false"}:
            cleaned["correct_index"] = 1
            cleaned["correct_indices"] = None
        else:
            cleaned["correct_indices"] = None
        if question_format == "multiple_choice" and choices is not None and correct_index is None:
            self.add_error("correct_index", "Choose the number of the correct answer.")
        elif question_format == "multiple_choice" and choices is not None and correct_index is not None and correct_index > len(choices):
            self.add_error("correct_index", "Choose a number that matches an answer choice.")
        return cleaned


class PracticeQuestionForm(PracticeQuizForm):
    title = None
    source_note = None
    difficulty = None
    time_limit_minutes = None
    show_answers_on_results = None


class CalendarImportForm(forms.Form):
    calendar_file = forms.FileField(
        label="ICS calendar file",
        help_text="Import up to 100 events from a UTF-8 .ics file, up to 512 KB.",
        widget=forms.ClearableFileInput(attrs={"accept": ".ics,text/calendar", "class": "form-control"}),
    )

    def clean_calendar_file(self):
        uploaded_file = self.cleaned_data["calendar_file"]
        if not uploaded_file.name.lower().endswith(".ics"):
            raise forms.ValidationError("Choose an .ics calendar file.")
        if uploaded_file.size > 512 * 1024:
            raise forms.ValidationError("Calendar files must be 512 KB or smaller.")
        return uploaded_file


class CalendarEventRescheduleForm(forms.Form):
    date = forms.DateField(
        input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(attrs={"type": "date"}),
    )


class FlashcardRescheduleForm(forms.Form):
    due_at = forms.CharField(
        max_length=16,
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
        label="New due date and time",
    )

    def clean_due_at(self):
        from .calendar_recurrence import _unique_local_datetime

        try:
            local_datetime = datetime.strptime(self.cleaned_data["due_at"], "%Y-%m-%dT%H:%M")
            return _unique_local_datetime(local_datetime, timezone.get_current_timezone())
        except (TypeError, ValueError) as exc:
            raise forms.ValidationError(str(exc) or "Enter a valid local date and time.") from exc


class GeneratedFlashcardDeleteForm(forms.Form):
    confirm_delete = forms.BooleanField(
        required=True,
        label="Permanently delete this AI-generated card and its review history",
    )


class NotesForm(forms.ModelForm):
    class Meta:
        model = Notes
        fields = ["title", "description", "category", "tags", "folder"]

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["folder"].required = False
        self.fields["folder"].queryset = NoteFolder.objects.filter(user=user) if user else NoteFolder.objects.none()


MAX_NOTE_ATTACHMENT_BYTES = 10 * 1024 * 1024
NOTE_ATTACHMENT_TYPES = {
    ".pdf": ("application/pdf", lambda header: header.startswith(b"%PDF-")),
    ".png": ("image/png", lambda header: header.startswith(b"\x89PNG\r\n\x1a\n")),
    ".jpg": ("image/jpeg", lambda header: header.startswith(b"\xff\xd8\xff")),
    ".jpeg": ("image/jpeg", lambda header: header.startswith(b"\xff\xd8\xff")),
    ".webp": ("image/webp", lambda header: len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP"),
    ".txt": ("text/plain; charset=utf-8", lambda header: b"\x00" not in header),
}


class NoteAttachmentForm(forms.Form):
    file = forms.FileField()

    def clean_file(self):
        uploaded_file = self.cleaned_data["file"]
        if uploaded_file.size > MAX_NOTE_ATTACHMENT_BYTES:
            raise forms.ValidationError("Attachments must be 10 MB or smaller.")
        file_extension = Path(uploaded_file.name).suffix.lower()
        file_type_spec = NOTE_ATTACHMENT_TYPES.get(file_extension)
        if file_type_spec is None:
            raise forms.ValidationError("Use a PDF, PNG, JPEG, WebP, or UTF-8 text file.")
        file_header = uploaded_file.read(32)
        uploaded_file.seek(0)
        content_type, matches_signature = file_type_spec
        if not matches_signature(file_header):
            raise forms.ValidationError("The file contents do not match its extension.")
        if file_extension == ".txt":
            file_contents = uploaded_file.read(MAX_NOTE_ATTACHMENT_BYTES + 1)
            uploaded_file.seek(0)
            try:
                file_contents.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise forms.ValidationError("Text attachments must use UTF-8 encoding.") from exc
            if b"\x00" in file_contents:
                raise forms.ValidationError("Text attachments cannot contain binary data.")
        self.cleaned_data["content_type"] = content_type
        return uploaded_file


class HomeworkAttachmentForm(NoteAttachmentForm):
    """Apply the same private, type-checked file policy to assignments."""


class NoteFolderForm(forms.ModelForm):
    class Meta:
        model = NoteFolder
        fields = ["name"]


class FlashcardForm(forms.ModelForm):
    class Meta:
        model = Flashcard
        fields = ["question", "answer", "subject", "source_note"]
        widgets = {"question": forms.Textarea(attrs={"rows": 2}), "answer": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["source_note"].required = False
        self.fields["source_note"].queryset = Notes.objects.filter(user=user, is_archived=False).order_by("title", "pk")


class AIFlashcardApprovalForm(forms.Form):
    approve = forms.BooleanField(required=True, label="I reviewed and approve this card")
    question = forms.CharField(max_length=2000, widget=forms.Textarea(attrs={"rows": 2}))
    answer = forms.CharField(max_length=4000, widget=forms.Textarea(attrs={"rows": 3}))
    subject = forms.CharField(max_length=80, required=False)


class AIQuizApprovalForm(forms.Form):
    title = forms.CharField(max_length=160)
    approve = forms.BooleanField(required=True, label="I reviewed and approve this quiz")

    def __init__(self, *args, questions, **kwargs):
        super().__init__(*args, **kwargs)
        self.question_count = len(questions)
        for index, question in enumerate(questions):
            self.fields[f"prompt_{index}"] = forms.CharField(
                max_length=1000, initial=question["prompt"],
                label=f"Question {index + 1}", widget=forms.Textarea(attrs={"rows": 2}),
            )
            self.fields[f"choices_{index}"] = forms.CharField(
                max_length=1200, initial="\n".join(question["choices"]),
                label=f"Choices for question {index + 1}",
                help_text="Enter one answer choice per line.",
                widget=forms.Textarea(attrs={"rows": 4}),
            )
            self.fields[f"correct_{index}"] = forms.IntegerField(
                min_value=1, initial=question["correct_index"] + 1,
                label=f"Correct choice number for question {index + 1}",
            )
            self.fields[f"explanation_{index}"] = forms.CharField(
                max_length=2000, required=False, initial=question["explanation"],
                label=f"Explanation for question {index + 1}",
                widget=forms.Textarea(attrs={"rows": 2}),
            )

    def clean(self):
        cleaned = super().clean()
        questions = []
        for index in range(self.question_count):
            prompt = cleaned.get(f"prompt_{index}", "").strip()
            choices = [
                choice.strip()
                for choice in cleaned.get(f"choices_{index}", "").splitlines()
                if choice.strip()
            ]
            correct_number = cleaned.get(f"correct_{index}")
            if (
                not 2 <= len(choices) <= 6
                or any(len(choice) > 200 for choice in choices)
                or len({choice.casefold() for choice in choices}) != len(choices)
            ):
                self.add_error(f"choices_{index}", "Enter 2–6 distinct choices of 200 characters or fewer, one per line.")
            elif correct_number and correct_number > len(choices):
                self.add_error(f"correct_{index}", "Choose a number matching one of the choices.")
            questions.append({
                "prompt": prompt,
                "choices": choices,
                "correct_index": (correct_number - 1) if correct_number else None,
                "explanation": cleaned.get(f"explanation_{index}", "").strip(),
            })
        cleaned["questions"] = questions
        return cleaned


class UserPreferencesForm(forms.ModelForm):
    timezone = forms.ChoiceField(choices=[])
    reminder_minutes = forms.IntegerField(min_value=5, max_value=10080, required=False)
    flashcard_max_interval_days = forms.IntegerField(min_value=1, max_value=3650, required=False)
    flashcard_scheduler = forms.ChoiceField(choices=[("sm2", "SM-2"), ("fsrs", "FSRS")], required=False)
    flashcard_desired_retention = forms.DecimalField(min_value=Decimal("0.70"), max_value=Decimal("0.97"), required=False)
    flashcard_learning_steps = forms.CharField(required=False, help_text="Comma-separated intervals such as 1m, 10m. Leave blank to disable.")
    flashcard_relearning_steps = forms.CharField(required=False, help_text="Comma-separated intervals such as 10m. Leave blank to disable.")

    class Meta:
        model = UserPreferences
        fields = [
            "timezone", "theme", "task_reminders", "homework_reminders",
            "exam_reminders", "calendar_event_reminders", "study_reminders",
            "daily_summary", "weekly_summary", "reminder_minutes", "academic_level", "subjects",
            "preferred_study_start", "preferred_study_end", "daily_review_target",
            "daily_new_card_target", "flashcard_max_interval_days", "flashcard_scheduler",
            "flashcard_desired_retention", "flashcard_learning_steps", "flashcard_relearning_steps",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from zoneinfo import available_timezones

        available_zones = sorted(available_timezones())
        self.fields["timezone"].choices = [(zone, zone) for zone in available_zones]

    def clean_reminder_minutes(self):
        return self.cleaned_data.get("reminder_minutes") or self.instance.reminder_minutes or 60

    def clean_flashcard_max_interval_days(self):
        return (
            self.cleaned_data.get("flashcard_max_interval_days")
            or self.instance.flashcard_max_interval_days or 3650
        )

    def clean_flashcard_scheduler(self):
        return self.cleaned_data.get("flashcard_scheduler") or self.instance.flashcard_scheduler or "sm2"

    def clean_flashcard_desired_retention(self):
        from decimal import Decimal

        return self.cleaned_data.get("flashcard_desired_retention") or self.instance.flashcard_desired_retention or Decimal("0.90")

    def _clean_flashcard_steps(self, field_name, default):
        if field_name not in self.data:
            return getattr(self.instance, field_name) or default
        value = self.cleaned_data.get(field_name, "")
        from .spaced_repetition import parse_learning_steps

        try:
            parse_learning_steps(value)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return ", ".join(part.strip().lower() for part in value.split(",") if part.strip())


class DashboardCustomizationForm(forms.Form):
    visible_sections = forms.MultipleChoiceField(
        choices=UserPreferences.DASHBOARD_SECTIONS,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Dashboard sections",
    )

    def clean_visible_sections(self):
        selected = self.cleaned_data["visible_sections"]
        if not selected:
            raise forms.ValidationError("Keep at least one dashboard section visible.")
        return selected


class AIQuestionForm(forms.Form):
    question = forms.CharField(
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 4, "maxlength": 2000, "class": "form-control"}),
        help_text="Do not include private or sensitive information.",
    )
    context_note = forms.ModelChoiceField(
        queryset=Notes.objects.none(), required=False,
        empty_label="General question (no note context)",
        label="Optional context note",
        help_text="Only the selected note is sent with your question. Archived notes are not available.",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    response_style = forms.ChoiceField(
        choices=AIStudyJob.RESPONSE_STYLE_CHOICES,
        initial="clear", required=False,
        label="Answer style",
        help_text="Note summaries, concepts, cards, and quiz drafts require a selected note with text.",
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["context_note"].queryset = Notes.objects.filter(
            user=user, is_archived=False,
        ).order_by("title", "pk")

    def clean_response_style(self):
        return self.cleaned_data.get("response_style") or "clear"

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("response_style") in {"summarize_note", "key_concepts", "flashcard_draft", "quiz_draft"}:
            note = cleaned.get("context_note")
            if note is None:
                self.add_error("context_note", "Select a note for this transformation.")
            elif not note.description.strip():
                self.add_error("context_note", "The selected note has no text to transform.")
        return cleaned

    def clean_flashcard_learning_steps(self):
        return self._clean_flashcard_steps("flashcard_learning_steps", "1m, 10m")

    def clean_flashcard_relearning_steps(self):
        return self._clean_flashcard_steps("flashcard_relearning_steps", "10m")


class StudySessionForm(forms.ModelForm):
    task = forms.ModelChoiceField(queryset=Todo.objects.none(), required=False)

    class Meta:
        model = StudySession
        fields = ["task", "subject", "notes"]

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["task"].queryset = Todo.objects.filter(
            user=user, is_archived=False, is_finished=False
        ).order_by("title", "pk")


class StudyGoalForm(forms.ModelForm):
    class Meta:
        model = StudyGoal
        fields = ["daily_minutes", "weekly_minutes"]


class CalendarEventForm(forms.ModelForm):
    starts_at = forms.DateTimeField(
        input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
    )
    ends_at = forms.DateTimeField(
        input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
    )

    class Meta:
        model = CalendarEvent
        fields = ["title", "description", "category", "starts_at", "ends_at", "is_all_day", "recurrence"]

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["recurrence"].required = False
        self.fields["recurrence"].initial = "none"

    def clean_recurrence(self):
        return self.cleaned_data.get("recurrence") or "none"

    def clean(self):
        cleaned = super().clean()
        starts_at, ends_at = cleaned.get("starts_at"), cleaned.get("ends_at")
        if starts_at and ends_at and ends_at <= starts_at:
            self.add_error("ends_at", "The event end must be after its start.")
        return cleaned


class AccountDeletionForm(forms.Form):
    password = forms.CharField(widget=forms.PasswordInput, label="Current password")
    confirm = forms.BooleanField(label="I understand this permanently deletes my account and data")


class DateInput(forms.DateInput):
    input_type = "date"


class DateTimeLocalInput(forms.DateTimeInput):
    input_type = "datetime-local"
    format = "%Y-%m-%dT%H:%M"


class HomeWorkForm(forms.ModelForm):
    notes = forms.CharField(
        required=False,
        max_length=10000,
        widget=forms.Textarea(attrs={"rows": 4, "maxlength": 10000}),
    )

    class Meta:
        model = HomeWork
        widgets = {"due": DateTimeLocalInput()}
        fields = [
            "subject", "course", "title", "description", "notes", "due", "recurrence", "priority",
            "estimated_minutes", "mastery_rating", "is_finished",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["mastery_rating"].required = False
        self.fields["mastery_rating"].empty_value = 0
        self.fields["recurrence"].required = False
        self.fields["recurrence"].initial = self.instance.recurrence if self.instance.pk else "none"

    def clean_recurrence(self):
        return self.cleaned_data.get("recurrence") or "none"

    def clean_course(self):
        return " ".join(self.cleaned_data.get("course", "").split())

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("recurrence", "none") != "none" and not cleaned.get("due"):
            self.add_error("due", "A recurring assignment needs a due date.")
        return cleaned


class DashboardForm(forms.Form):
    text = forms.CharField(max_length=200, label="Enter Your Search:", required=False)

    def clean_text(self):
        value = self.cleaned_data.get("text", "") or ""
        return value.strip()


class ToDoForm(forms.ModelForm):
    class Meta:
        model = Todo
        fields = [
            "title", "description", "notes", "category", "tags", "due", "recurrence",
            "priority", "estimated_minutes", "mastery_rating", "status", "is_finished",
        ]
        widgets = {"due": DateTimeLocalInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["mastery_rating"].required = False
        self.fields["mastery_rating"].empty_value = 0
        self.fields["due"].required = False
        self.fields["recurrence"].required = False
        self.fields["recurrence"].initial = (
            self.instance.recurrence if self.instance.pk else "none"
        )
        self.fields["estimated_minutes"].min_value = 5
        self.fields["estimated_minutes"].max_value = 480
        self.fields["status"].required = False

    def clean_recurrence(self):
        return self.cleaned_data.get("recurrence") or "none"

    def clean_category(self):
        return " ".join(self.cleaned_data.get("category", "").split())

    def clean_tags(self):
        value = self.cleaned_data.get("tags", "")
        tags = []
        seen = set()
        for raw_tag in value.split(","):
            tag = " ".join(raw_tag.split()).casefold()
            if not tag or tag in seen:
                continue
            if len(tag) > 40:
                raise forms.ValidationError("Each tag must be 40 characters or fewer.")
            seen.add(tag)
            tags.append(tag)
        if len(tags) > 10:
            raise forms.ValidationError("Use no more than 10 tags per task.")
        return ", ".join(tags)

    def clean(self):
        cleaned_data = super().clean()
        cleaned_data["status"] = cleaned_data.get("status") or (
            self.instance.status if self.instance.pk else "todo"
        )
        if cleaned_data.get("is_finished"):
            cleaned_data["status"] = "done"
        elif cleaned_data["status"] == "done":
            cleaned_data["is_finished"] = True
        if cleaned_data.get("recurrence", "none") != "none" and not cleaned_data.get("due"):
            self.add_error("due", "A recurring task needs a due date.")
        return cleaned_data


class TodoSubtaskForm(forms.ModelForm):
    class Meta:
        model = TodoSubtask
        fields = ["title"]
        widgets = {"title": forms.TextInput(attrs={"autocomplete": "off"})}


class TodoDependencyForm(forms.Form):
    prerequisite = forms.ModelChoiceField(
        queryset=Todo.objects.none(), label="This task depends on"
    )

    def __init__(self, *args, user, task, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["prerequisite"].queryset = Todo.objects.filter(
            user=user, is_archived=False
        ).exclude(pk=task.pk).order_by("title", "pk")


class HomeworkStepForm(forms.ModelForm):
    class Meta:
        model = HomeworkStep
        fields = ["title"]


class ConversionForm(forms.Form):
    CHOICES = [("length", "Length"), ("mass", "Mass")]
    measurement = forms.ChoiceField(choices=CHOICES, widget=forms.RadioSelect)


class ConversationLengthForm(forms.Form):
    CHOICES = [("yard", "Yard"), ("foot", "Foot")]
    input = forms.IntegerField(
        required=False,
        label=False,
        min_value=0,
        widget=forms.NumberInput(attrs={"placeholder": "Enter the number"}),
    )
    measure1 = forms.CharField(label="", widget=forms.Select(choices=CHOICES))
    measure2 = forms.CharField(label="", widget=forms.Select(choices=CHOICES))


class ConversationMassForm(forms.Form):
    CHOICES = [("pound", "Pound"), ("kilogram", "Kilogram")]
    input = forms.IntegerField(
        required=False,
        label=False,
        min_value=0,
        widget=forms.NumberInput(attrs={"placeholder": "Enter the number"}),
    )
    measure1 = forms.CharField(label="", widget=forms.Select(choices=CHOICES))
    measure2 = forms.CharField(label="", widget=forms.Select(choices=CHOICES))


class UserRegistrationForm(UserCreationForm):
    class Meta:
        model = User
        fields = ["username", "password1", "password2"]


class OnboardingForm(forms.Form):
    academic_level = forms.ChoiceField(choices=UserPreferences.ACADEMIC_LEVEL_CHOICES, required=False)
    subjects = forms.CharField(max_length=500, required=False, help_text="Separate subjects with commas.")
    preferred_study_start = forms.TimeField(required=False, widget=forms.TimeInput(attrs={"type": "time"}))
    preferred_study_end = forms.TimeField(required=False, widget=forms.TimeInput(attrs={"type": "time"}))
    timezone = forms.ChoiceField(choices=[])
    theme = forms.ChoiceField(choices=UserPreferences.THEME_CHOICES)
    task_reminders = forms.BooleanField(required=False, initial=True)
    homework_reminders = forms.BooleanField(required=False, initial=True)
    exam_reminders = forms.BooleanField(required=False, initial=True)
    calendar_event_reminders = forms.BooleanField(required=False, initial=True)
    study_reminders = forms.BooleanField(required=False, initial=False)
    daily_summary = forms.BooleanField(required=False, initial=False)
    weekly_summary = forms.BooleanField(required=False, initial=False)
    reminder_minutes = forms.IntegerField(min_value=5, max_value=10080, initial=60)
    daily_minutes = forms.IntegerField(min_value=1, max_value=1440, initial=60)
    weekly_minutes = forms.IntegerField(min_value=1, max_value=10080, initial=300)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from zoneinfo import available_timezones

        available_zones = sorted(available_timezones())
        self.fields["timezone"].choices = [(zone, zone) for zone in available_zones]

    def clean_subjects(self):
        normalized_subjects = []
        seen_subject_keys = set()
        for raw in self.cleaned_data.get("subjects", "").split(","):
            subject = " ".join(raw.split())[:60]
            subject_key = subject.casefold()
            if subject and subject_key not in seen_subject_keys:
                normalized_subjects.append(subject)
                seen_subject_keys.add(subject_key)
        if len(normalized_subjects) > 20:
            raise forms.ValidationError("Enter no more than 20 subjects.")
        return ", ".join(normalized_subjects)
