"""The "web" plug-in: web search and page reading run by the model API
itself (server tools). Read-only by nature. Each search costs about $0.01
and is counted against the budget; reading a page costs only its tokens."""

from __future__ import annotations

from ..config import ResearchConfig
from ..plugins.registry import PluginManifest, ToolSpec


def build(cfg: ResearchConfig) -> PluginManifest:
    return PluginManifest(
        name="web",
        description="Web search ($0.01 per search) and page reading through the model API (read-only).",
        agents=("research", "jobs"),
        tools=(
            ToolSpec("web_search", "Search the web.", {}, None,
                     server_tool={"type": cfg.web_search_tool, "name": "web_search",
                                  "max_uses": cfg.searches_per_call}),
            ToolSpec("web_fetch", "Read a web page found by search.", {}, None,
                     server_tool={"type": cfg.web_fetch_tool, "name": "web_fetch",
                                  "max_uses": cfg.searches_per_call}),
        ),
    )
