"""Helpers for pagination links that preserve the current filters."""

from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def page_url(context, number):
    params = context["request"].GET.copy()
    params["page"] = str(number)
    return f"?{params.urlencode()}"


@register.simple_tag(takes_context=True)
def page_window(context, radius=2):
    page_obj = context.get("page_obj")
    if page_obj is None:
        return []

    current = page_obj.number
    last = page_obj.paginator.num_pages
    window = [
        number if number in {1, last} or abs(number - current) <= radius else None
        for number in range(1, last + 1)
    ]
    collapsed = []
    for number in window:
        if number is None and collapsed and collapsed[-1] is None:
            continue
        collapsed.append(number)
    if collapsed and collapsed[-1] is None:
        collapsed.pop()
    return collapsed
