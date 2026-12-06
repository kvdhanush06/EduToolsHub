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

    current_page = page_obj.number
    final_page = page_obj.paginator.num_pages
    visible_pages = [
        page_number
        if page_number in {1, final_page} or abs(page_number - current_page) <= radius
        else None
        for page_number in range(1, final_page + 1)
    ]
    page_items = []
    for page_number in visible_pages:
        if page_number is None and page_items and page_items[-1] is None:
            continue
        page_items.append(page_number)
    if page_items and page_items[-1] is None:
        page_items.pop()
    return page_items
