"""Local time parsing and formatting in the owner's timezone."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone, tzinfo

_DATETIME = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{1,2}):(\d{2})$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME = re.compile(r"^(\d{1,2}):(\d{2})$")
FORMATS_HELP = "YYYY-MM-DD HH:MM, YYYY-MM-DD or HH:MM"


class TimeParseError(ValueError):
    pass


def parse_hhmm(text: str) -> tuple[int, int]:
    m = _TIME.match(text.strip())
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise TimeParseError(f"Use HH:MM (24-hour), not {text!r}")
    return int(m[1]), int(m[2])


def parse_local(text: str, tz: tzinfo, now: datetime) -> tuple[datetime, bool]:
    """Parse local time text. Returns (UTC datetime, all_day).

    'YYYY-MM-DD HH:MM' is an exact time, 'YYYY-MM-DD' an all-day date, and
    'HH:MM' the next time that clock time comes round."""
    s = text.strip()
    try:
        if m := _DATETIME.match(s):
            local = datetime.combine(date.fromisoformat(m[1]), time(int(m[2]), int(m[3])), tzinfo=tz)
            return local.astimezone(timezone.utc), False
        if _DATE.match(s):
            local = datetime.combine(date.fromisoformat(s), time(0, 0), tzinfo=tz)
            return local.astimezone(timezone.utc), True
        if _TIME.match(s):
            hour, minute = parse_hhmm(s)
            local_now = now.astimezone(tz)
            local = datetime.combine(local_now.date(), time(hour, minute), tzinfo=tz)
            if local <= local_now:
                local = datetime.combine(local.date() + timedelta(days=1), time(hour, minute), tzinfo=tz)
            return local.astimezone(timezone.utc), False
    except ValueError as exc:
        raise TimeParseError(f"Invalid date or time {text!r}: {exc}") from None
    raise TimeParseError(f"Use {FORMATS_HELP}, not {text!r}")


def fmt_local(dt: datetime, tz: tzinfo, *, with_date: bool = True, all_day: bool = False) -> str:
    local = dt.astimezone(tz)
    day = f"{local:%a} {local.day} {local:%b}"
    if all_day:
        return day
    return f"{day} {local:%H:%M}" if with_date else f"{local:%H:%M}"
