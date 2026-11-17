"""Bounded token search helpers for user-owned workspace lists."""

import re

from django.db.models import Q


MAX_QUERY_LENGTH = 200
MAX_QUERY_TOKENS = 8
TOKEN_PATTERN = re.compile(r"[^\w]+", re.UNICODE)


def query_tokens(query):
    """Return unique searchable words, ignoring one-character tokens."""
    normalized = (query or "")[:MAX_QUERY_LENGTH].casefold()
    tokens = []
    seen = set()
    for token in TOKEN_PATTERN.split(normalized):
        if len(token) >= 2 and token not in seen:
            tokens.append(token)
            seen.add(token)
        if len(tokens) >= MAX_QUERY_TOKENS:
            break
    return tokens


def filter_all_tokens(queryset, query, field_lookups):
    """Require each query token to occur in at least one configured field."""
    tokens = query_tokens(query)
    if not (query or "").strip():
        return queryset
    if not tokens:
        return queryset.none()

    for token in tokens:
        fields_match = Q()
        for lookup in field_lookups:
            fields_match |= Q(**{f"{lookup}__icontains": token})
        queryset = queryset.filter(fields_match)
    return queryset
