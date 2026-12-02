"""Bounded parser for the RFC 5545 calendar fields accepted by EduToolsHub."""

import re
from datetime import date, datetime, time, timedelta, timezone as datetime_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .models import CalendarEvent


MAX_ICS_BYTES = 512 * 1024
MAX_ICS_EVENTS = 100
_DATE_VALUE = re.compile(r"^\d{8}$")
_DATETIME_VALUE = re.compile(r"^(\d{8}T\d{6})(Z?)$")


def _unescape_ics_text(value):
    return re.sub(r"\\([\\,;nN])", lambda match: {
        "n": "\n", "N": "\n", "\\": "\\", ",": ",", ";": ";",
    }[match.group(1)], value)


def _parse_datetime(value, params, default_timezone):
    if params.get("VALUE", "").upper() == "DATE" or _DATE_VALUE.fullmatch(value):
        try:
            parsed_date = datetime.strptime(value, "%Y%m%d").date()
        except ValueError as exc:
            raise ValueError("An event contains an invalid calendar date.") from exc
        return datetime.combine(parsed_date, time.min, tzinfo=default_timezone), True

    match = _DATETIME_VALUE.fullmatch(value)
    if not match:
        raise ValueError("An event contains an unsupported date or time format.")
    try:
        parsed = datetime.strptime(match.group(1), "%Y%m%dT%H%M%S")
    except ValueError as exc:
        raise ValueError("An event contains an invalid date or time.") from exc
    if match.group(2):
        return parsed.replace(tzinfo=datetime_timezone.utc), False
    tzid = params.get("TZID")
    if tzid:
        try:
            event_timezone = ZoneInfo(tzid)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("An event uses an unknown time zone.") from exc
    else:
        event_timezone = default_timezone
    return parsed.replace(tzinfo=event_timezone), False


def _event_from_properties(properties, default_timezone):
    if any(name in properties for name in ("DURATION", "RDATE", "EXDATE")):
        raise ValueError("An event contains unsupported timing or recurrence details.")
    summary_values = properties.get("SUMMARY", [])
    title = _unescape_ics_text(summary_values[0][1]).strip() if summary_values else ""
    title = " ".join(title.split())
    if not title or len(title) > 200:
        raise ValueError("Each event needs a title of 1 to 200 characters.")

    starts = properties.get("DTSTART", [])
    if not starts:
        raise ValueError("Each event needs a start date and time.")
    starts_at, is_all_day = _parse_datetime(starts[0][1], starts[0][0], default_timezone)

    ends = properties.get("DTEND", [])
    if ends:
        ends_at, end_is_all_day = _parse_datetime(ends[0][1], ends[0][0], default_timezone)
        if end_is_all_day != is_all_day:
            raise ValueError("An event's start and end must both be all-day or timed.")
    elif is_all_day:
        ends_at = starts_at + timedelta(days=1)
    else:
        ends_at = starts_at + timedelta(hours=1)
    if ends_at <= starts_at:
        raise ValueError("Each event must end after it starts.")

    recurrence = "none"
    rules = properties.get("RRULE", [])
    if rules:
        rule = {}
        for item in rules[0][1].split(";"):
            if "=" not in item:
                raise ValueError("An event contains an invalid recurrence rule.")
            key, value = item.split("=", 1)
            rule[key.upper()] = value.upper()
        if set(rule) - {"FREQ", "INTERVAL"} or rule.get("INTERVAL", "1") != "1":
            raise ValueError("An event contains unsupported recurrence details.")
        recurrence = {"WEEKLY": "weekly", "MONTHLY": "monthly"}.get(rule.get("FREQ"))
        if recurrence is None:
            raise ValueError("An event contains an unsupported recurrence frequency.")
    if properties.get("RECURRENCE-ID"):
        raise ValueError("Recurring event exceptions are not supported by this import.")

    descriptions = properties.get("DESCRIPTION", [])
    description = _unescape_ics_text(descriptions[0][1]) if descriptions else ""
    description = "".join(
        character for character in description
        if character in "\n\t" or ord(character) >= 32
    )
    categories = properties.get("CATEGORIES", [])
    category = _unescape_ics_text(categories[0][1].split(",", 1)[0]).strip().lower() if categories else "other"
    valid_categories = {value for value, _label in CalendarEvent.CATEGORY_CHOICES}
    if category not in valid_categories:
        category = "other"

    return {
        "title": title,
        "description": description,
        "category": category,
        "starts_at": starts_at,
        "ends_at": ends_at,
        "is_all_day": is_all_day,
        "recurrence": recurrence,
    }


def parse_ics_events(content, default_timezone):
    """Parse a small calendar file, rejecting data the model cannot preserve."""
    if not isinstance(content, bytes):
        raise ValueError("The calendar file could not be read.")
    if len(content) > MAX_ICS_BYTES:
        raise ValueError("Calendar files must be 512 KB or smaller.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("Calendar files must use UTF-8 text encoding.") from exc

    unfolded = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.startswith((" ", "\t")):
            if not unfolded:
                raise ValueError("The calendar file has an invalid folded line.")
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)

    stack = []
    in_calendar = False
    current_event = None
    parsed_events = []
    for line in unfolded:
        if not line:
            continue
        upper = line.upper()
        if upper == "BEGIN:VCALENDAR":
            if in_calendar:
                raise ValueError("The calendar file has nested calendar data.")
            in_calendar = True
            stack = ["VCALENDAR"]
            continue
        if upper == "END:VCALENDAR":
            if not in_calendar or current_event is not None or stack != ["VCALENDAR"]:
                raise ValueError("The calendar file has unclosed event data.")
            in_calendar = False
            stack = []
            continue
        if not in_calendar:
            continue
        if upper.startswith("BEGIN:"):
            component = upper.split(":", 1)[1]
            stack.append(component)
            if component == "VEVENT" and current_event is None:
                current_event = {}
            continue
        if upper.startswith("END:"):
            component = upper.split(":", 1)[1]
            if not stack or stack[-1] != component:
                raise ValueError("The calendar file has mismatched component boundaries.")
            if component == "VEVENT":
                if current_event is None:
                    raise ValueError("The calendar file has an unexpected event end.")
                parsed_events.append(_event_from_properties(current_event, default_timezone))
                current_event = None
                if len(parsed_events) > MAX_ICS_EVENTS:
                    raise ValueError("Calendar files may contain no more than 100 events.")
            stack.pop()
            continue
        if current_event is None or stack[-1] != "VEVENT":
            continue
        if ":" not in line:
            raise ValueError("The calendar file contains an invalid event property.")
        header, value = line.split(":", 1)
        pieces = header.split(";")
        name = pieces[0].upper()
        params = {}
        for parameter in pieces[1:]:
            if "=" not in parameter:
                raise ValueError("The calendar file contains an invalid property parameter.")
            key, param_value = parameter.split("=", 1)
            params[key.upper()] = param_value.strip('"')
        current_event.setdefault(name, []).append((params, value))

    if in_calendar or current_event is not None:
        raise ValueError("The calendar file is incomplete.")
    if not parsed_events:
        raise ValueError("The calendar file contains no events.")
    return parsed_events
