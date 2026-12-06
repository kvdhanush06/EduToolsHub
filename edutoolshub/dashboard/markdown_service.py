"""Render saved note Markdown as sanitized, read-only HTML."""

import re

import bleach
from markdown_it import MarkdownIt
from markdown_it.rules_core import StateCore
from markdown_it.token import Token


ALLOWED_TAGS = {
    "a",
    "blockquote",
    "br",
    "code",
    "del",
    "em",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "input",
    "li",
    "ol",
    "p",
    "pre",
    "strong",
    "table",
    "tbody",
    "td",
    "th",
    "thead",
    "tr",
    "ul",
}
ALLOWED_ATTRIBUTES = {
    "a": ["href", "title"],
    "input": ["type", "checked", "disabled", "aria-label"],
    "td": ["align"],
    "th": ["align"],
}
ALLOWED_PROTOCOLS = {"http", "https", "mailto"}
TASK_MARKER = re.compile(r"^\[([ \txX])\](?:[ \t]+|(?=\n|$))")


def mark_tasklist_items(state: StateCore) -> None:
    """Remove task markers before inline parsing and record their state."""
    for list_item_index, token in enumerate(state.tokens):
        if token.type != "list_item_open":
            continue
        paragraph_token, inline_token = state.tokens[
            list_item_index + 1:list_item_index + 3
        ]
        if paragraph_token.type != "paragraph_open" or inline_token.type != "inline":
            continue
        marker = TASK_MARKER.match(inline_token.content)
        if marker:
            inline_token.meta = inline_token.meta or {}
            inline_token.meta["tasklist_checked"] = marker.group(1).lower() == "x"
            inline_token.content = inline_token.content[marker.end():]


def add_tasklist_controls(state: StateCore) -> None:
    """Prepend trusted, disabled controls to parsed checklist item text."""
    for token in state.tokens:
        if token.type != "inline" or not token.meta or "tasklist_checked" not in token.meta:
            continue
        checked = " checked" if token.meta["tasklist_checked"] else ""
        control = Token(
            "html_inline",
            "",
            0,
            content=(
                f'<input type="checkbox" disabled{checked} '
                'aria-label="Checklist item"> '
            ),
        )
        token.children.insert(0, control)


def render_markdown(value):
    """Convert Markdown to a small safe HTML subset for note display.

    Raw HTML and images are not supported. Checklist controls are rendered
    as disabled inputs so viewing a note cannot change its saved content.
    """
    parser = MarkdownIt("commonmark", {"html": False})
    parser.enable("table")
    parser.core.ruler.before("inline", "mark_tasklist_items", mark_tasklist_items)
    parser.core.ruler.after("inline", "add_tasklist_controls", add_tasklist_controls)
    rendered = parser.render(value or "")
    return bleach.clean(
        rendered,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        protocols=ALLOWED_PROTOCOLS,
        strip=True,
    )
