from django.conf import settings
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DEFAULT_PERMISSIONS_POLICY = "geolocation=(), microphone=(), camera=(), payment=(), usb=()"


class PrivateResponseHeadersMiddleware:
    """Set privacy and baseline browser security headers on each response."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if getattr(getattr(request, "user", None), "is_authenticated", False):
            response["Cache-Control"] = "private, no-store, max-age=0"
            response["X-Robots-Tag"] = "noindex, nofollow"
        response.setdefault(
            "Permissions-Policy",
            getattr(settings, "PERMISSIONS_POLICY", DEFAULT_PERMISSIONS_POLICY),
        )
        response.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        response.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        response.setdefault("X-Content-Type-Options", "nosniff")
        response.setdefault(
            "Referrer-Policy",
            getattr(settings, "SECURE_REFERRER_POLICY", "same-origin"),
        )
        return response


class UserTimezoneMiddleware:
    """Activate only a validated timezone saved for the authenticated user."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.utils import timezone

        timezone.deactivate()
        if getattr(getattr(request, "user", None), "is_authenticated", False):
            zone_name = request.session.get("django_timezone")
            if not zone_name:
                preferences = getattr(request.user, "preferences", None)
                zone_name = getattr(preferences, "timezone", None)
            if zone_name:
                try:
                    timezone.activate(ZoneInfo(zone_name))
                except (ZoneInfoNotFoundError, ValueError, TypeError):
                    timezone.deactivate()
        try:
            return self.get_response(request)
        finally:
            timezone.deactivate()
