"""Extract complete Markdown-style code fences for safe review display."""

import re


FENCED_CODE_PATTERN = re.compile(r"\A```[^\r\n]*\r?\n(?P<code>[\s\S]+?)\r?\n```\Z")


def fenced_code_content(value):
    """Return code only when the entire value is one fenced block."""
    if not isinstance(value, str):
        return None
    match = FENCED_CODE_PATTERN.fullmatch(value)
    return match.group("code") if match else None
