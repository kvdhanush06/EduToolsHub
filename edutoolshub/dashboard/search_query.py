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


def _candidate_words(row, field_lookups):
    """Collect searchable words from one bounded candidate row."""
    words = set()
    for field in field_lookups:
        value = row.get(field)
        if isinstance(value, (list, tuple)):
            value = " ".join(str(part) for part in value)
        words.update(
            word
            for word in TOKEN_PATTERN.split(str(value or "").casefold()[:2000])
            if len(word) >= 4
        )
    return words


def fuzzy_search(queryset, query, field_lookups, ordering, limit=10, candidate_limit=500):
    """Return bounded typo-tolerant matches from an already scoped queryset."""
    tokens = query_tokens(query)
    if not tokens or any(len(token) < 4 for token in tokens):
        return []

    candidate_rows = list(
        queryset.order_by(*ordering).values("pk", *field_lookups)[:candidate_limit]
    )
    matching_candidates = []
    for row in candidate_rows:
        candidate_words = _candidate_words(row, field_lookups)
        similarity_scores = []
        for token in tokens:
            best_similarity = max(
                (SequenceMatcher(None, token, word).ratio() for word in candidate_words),
                default=0,
            )
            if best_similarity < 0.78:
                break
            similarity_scores.append(best_similarity)
        if len(similarity_scores) == len(tokens):
            matching_candidates.append((sum(similarity_scores) / len(tokens), row["pk"]))

    matching_candidates.sort(key=lambda result: (-result[0], result[1]))
    selected_matches = matching_candidates[:limit]
    if not selected_matches:
        return []
    selected_ids = [primary_key for _, primary_key in selected_matches]
    objects_by_id = {
        item.pk: item for item in queryset.filter(pk__in=selected_ids)
    }
    return [
        objects_by_id[primary_key]
        for _, primary_key in selected_matches
        if primary_key in objects_by_id
    ]
