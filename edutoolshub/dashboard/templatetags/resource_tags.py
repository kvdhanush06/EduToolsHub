"""Template filters for external URLs returned by learning providers."""

from urllib.parse import urlsplit

from django import template


register = template.Library()

_ALLOWED_HOST_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "ytimg.com",
    "google.com",
    "googleusercontent.com",
    "wikipedia.org",
    "wiktionary.org",
    "dictionaryapi.dev",
)


@register.filter
def external_url(value):
    """Return an absolute HTTP(S) URL from a supported provider host only."""
    if not isinstance(value, str) or not value:
        return ""
    try:
        parsed = urlsplit(value)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        # Reject userinfo and nonstandard ports even when the hostname matches.
        port = parsed.port
    except ValueError:
        return ""

    if parsed.scheme.lower() not in {"http", "https"} or not hostname:
        return ""
    if parsed.username is not None or parsed.password is not None:
        return ""
    if port is not None and port != (443 if parsed.scheme.lower() == "https" else 80):
        return ""
    if not any(
        hostname == domain or hostname.endswith(f".{domain}")
        for domain in _ALLOWED_HOST_DOMAINS
    ):
        return ""
    return value
