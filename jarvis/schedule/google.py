"""Google Calendar provider: interface placeholder, not connected.

Connecting it is a Phase 4 plug-in step that needs the owner's approval:
read-only access first (list events), write access only after a separate
approval. Even then, moving or deleting events and inviting people always
goes through the approval gate. Until then the local calendar is used.
"""

from __future__ import annotations

from .calendar import CalendarError


class CalendarNotConnected(CalendarError):
    pass


class GoogleCalendarProvider:
    source = "google"

    def __init__(self, *args, **kwargs) -> None:
        raise CalendarNotConnected(
            "Google Calendar is not connected. It will be added as a plug-in after you approve it, "
            "read-only first. The local calendar is used meanwhile.")
