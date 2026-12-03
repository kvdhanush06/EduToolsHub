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
    recent = [
        value.strip() for value in values
        if isinstance(value, str) and value.strip() and len(value.strip()) <= 200
    ]
    return {"recent_global_searches": recent[:8]}
