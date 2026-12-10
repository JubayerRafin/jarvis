"""Example read-only plug-in: tells the current date and time.

Copy this file as a template for new plug-ins. It is disabled until the
owner sends /plugin_approve clock read in Telegram.
"""

from __future__ import annotations

from datetime import tzinfo

from ..timeutil import utcnow
from .registry import PluginManifest, ToolSpec


def build(tz: tzinfo) -> PluginManifest:
    def current_time(_: dict) -> str:
        return utcnow().astimezone(tz).strftime("%A %Y-%m-%d %H:%M %Z")

    return PluginManifest(
        name="clock",
        description="Current date and time in your timezone (read-only).",
        tools=(ToolSpec(
            name="clock_now",
            description="Get the current date and time in the owner's timezone.",
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            handler=current_time,
        ),),
    )
