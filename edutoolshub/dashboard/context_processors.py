"""Small session-scoped UI context values."""


def recent_global_searches(request):
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return {"recent_global_searches": []}
    if request.session.get("recent_global_search_user_id") != user.pk:
        return {"recent_global_searches": []}
    values = request.session.get("recent_global_searches", [])
    if not isinstance(values, list):
        return {"recent_global_searches": []}
    recent_searches = []
    for value in values:
        if not isinstance(value, str):
            continue

        search_term = value.strip()
        if search_term and len(search_term) <= 200:
            recent_searches.append(search_term)

    return {"recent_global_searches": recent_searches[:8]}
