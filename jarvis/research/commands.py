"""/papers: direct paper search from Telegram. Free (no model), read-only,
and only after the owner approves the papers plug-in."""

from __future__ import annotations

from ..plugins.registry import PluginRegistry
from .papers import PaperSearch, format_results


class ResearchCommands:
    def __init__(self, search: PaperSearch, plugins: PluginRegistry) -> None:
        self.search = search
        self.plugins = plugins

    async def papers(self, query: str) -> str:
        if not query.strip():
            return "Usage: /papers <keywords>"
        if not self.plugins.is_approved("papers", "read"):
            raise ValueError("Paper search is not approved yet. Send /plugin_approve papers read first.")
        papers, notes = await self.search.search(query, limit=8)
        return format_results(query, papers, notes, with_abstracts=False)
