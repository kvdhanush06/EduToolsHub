"""Small, safe helpers for the flashcard cloze text convention."""

import re


CLOZE_PATTERN = re.compile(r"\{\{c[1-9][0-9]*::([^{}]+)\}\}", re.IGNORECASE)
CLOZE_MARKER = "{{c"
CLOZE_VALIDATION_MESSAGE = "Use cloze deletions like {{c1::answer}} with a non-empty answer."


def has_cloze_markup(value):
    return isinstance(value, str) and CLOZE_MARKER in value.lower()


def validate_cloze_markup(value):
    """Reject malformed cloze tokens while leaving ordinary card text alone."""
    if not has_cloze_markup(value):
        return True
    matches = list(CLOZE_PATTERN.finditer(value))
    remainder = CLOZE_PATTERN.sub("", value)
    return bool(matches) and CLOZE_MARKER not in remainder.lower()


def cloze_prompt(value, blank="______"):
    """Replace each valid deletion with an accessible visible blank marker."""
    return CLOZE_PATTERN.sub(blank, value)
