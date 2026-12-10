"""General worker: handles any task that no specialised worker owns."""

from __future__ import annotations

from .tooling import ToolWorker


class GeneralWorker(ToolWorker):
    name = "general"
    description = "Any task no other worker owns: writing, research, planning, coding help, analysis."
