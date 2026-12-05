"""Small crawler endpoints for the public part of EduToolsHub."""

from xml.etree import ElementTree

from django.http import HttpResponse
from django.urls import reverse


SITEMAP_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"
ElementTree.register_namespace("", SITEMAP_NAMESPACE)

PRIVATE_PATHS = (
    "/admin/",
    "/logout/",
    "/profile/",
    "/notes/",
    "/homework/",
    "/youtube/",
    "/todo/",
    "/books/",
    "/dictionary/",
    "/wiki/",
    "/resources/search/",
    "/conversion/",
    "/update_homework/",
    "/update_todo/",
    "/delete_homework/",
    "/edit_homework/",
    "/delete_todo/",
    "/edit_todo/",
    "/delete_note/",
    "/edit_note/",
    "/notes_detail/",
)


def sitemap(request):
    """List canonical public pages, excluding authenticated workspaces."""
    urlset = ElementTree.Element(f"{{{SITEMAP_NAMESPACE}}}urlset")
    for route_name in ("home", "spaced-repetition-guide"):
        url = ElementTree.SubElement(urlset, f"{{{SITEMAP_NAMESPACE}}}url")
        location = ElementTree.SubElement(url, f"{{{SITEMAP_NAMESPACE}}}loc")
        location.text = request.build_absolute_uri(reverse(route_name))
    document = ElementTree.tostring(urlset, encoding="utf-8", xml_declaration=True)
    return HttpResponse(document, content_type="application/xml")


def robots(request):
    """Tell crawlers where the sitemap lives and which routes are private."""
    lines = ["User-agent: *"]
    lines.extend(f"Disallow: {path}" for path in PRIVATE_PATHS)
    lines.extend((f"Sitemap: {request.build_absolute_uri(reverse('sitemap'))}", ""))
    return HttpResponse("\n".join(lines), content_type="text/plain; charset=utf-8")
