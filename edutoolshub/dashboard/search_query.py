"""Bounded token search helpers for user-owned workspace lists."""

import re
from difflib import SequenceMatcher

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


def fuzzy_search(queryset, query, field_lookups, ordering, limit=10, candidate_limit=500):
    """Return bounded typo-tolerant matches from an already scoped queryset."""
    tokens = query_tokens(query)
    if not tokens or any(len(token) < 4 for token in tokens):
        return []

    candidates = list(queryset.order_by(*ordering).values("pk", *field_lookups)[:candidate_limit])
    scored = []
    for row in candidates:
        words = set()
        for field in field_lookups:
            value = row.get(field)
            if isinstance(value, (list, tuple)):
                value = " ".join(str(part) for part in value)
            words.update(
                word for word in TOKEN_PATTERN.split(str(value or "").casefold()[:2000])
                if len(word) >= 4
            )
        token_scores = []
        for token in tokens:
            best = max((SequenceMatcher(None, token, word).ratio() for word in words), default=0)
            if best < 0.78:
                break
            token_scores.append(best)
        if len(token_scores) == len(tokens):
            scored.append((sum(token_scores) / len(tokens), row["pk"]))

    scored.sort(key=lambda result: (-result[0], result[1]))
    selected = scored[:limit]
    if not selected:
        return []
    by_pk = {item.pk: item for item in queryset.filter(pk__in=[pk for _, pk in selected])}
    return [by_pk[pk] for _, pk in selected if pk in by_pk]
