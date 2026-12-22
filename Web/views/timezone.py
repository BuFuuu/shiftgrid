from flask import request

from ..routes import web_bp, service, require_loaded

# IANA zones offered in the display menu. Kept short; Berlin is the default.
TIMEZONE_CHOICES = (
    "Europe/Berlin",
    "UTC",
    "Europe/London",
    "America/New_York",
    "America/Los_Angeles",
    "Asia/Tokyo",
    "Australia/Sydney",
)


@web_bp.app_context_processor
def _timezone_context():
    """The display menu sits on every page (base.html), so every page needs the
    zones. `timezone` is None while no project is loaded: it is a project setting."""
    s = service()
    return {
        "timezone_choices": TIMEZONE_CHOICES,
        "timezone": s.current.timezone if s.is_loaded else None,
    }


@web_bp.post("/project/timezone")
@require_loaded
def set_timezone():
    """Set the timezone all timestamps of this project are shown in"""
    s = service()
    tz = request.form.get("timezone", "").strip()
    if tz not in TIMEZONE_CHOICES:
        return "Unknown timezone.", 400
    s.current.set_timezone(tz)
    s.save(s.current)
    return "", 204
