"""Paper search over free, read-only APIs: arXiv and Semantic Scholar.

Results are merged, de-duplicated by title and sorted newest first, which is
the order novelty checks need. Only the search words are sent; no personal
data. This is the "papers" plug-in and stays off until the owner approves it.
"""

from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import httpx

from ..plugins.registry import PluginManifest, ToolSpec

ARXIV_URL = "https://export.arxiv.org/api/query"
S2_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
ATOM = {"a": "http://www.w3.org/2005/Atom"}
USER_AGENT = "jarvis-research/0.1"


@dataclass(frozen=True)
class Paper:
    title: str
    date: str          # YYYY-MM-DD, YYYY-MM or YYYY
    authors: tuple[str, ...]
    url: str
    venue: str
    abstract: str
    source: str

    def line(self) -> str:
        who = ", ".join(self.authors[:3]) + (" et al." if len(self.authors) > 3 else "")
        venue = f" · {self.venue}" if self.venue else ""
        return f"[{self.date or 'n.d.'}] {self.title} — {who}{venue}\n  {self.url}"


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", title.lower())


class PaperSearch:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 20.0) -> None:
        self._transport = transport
        self._timeout = timeout
        self._client: httpx.AsyncClient | None = None

    @property
    def _http(self) -> httpx.AsyncClient:
        # Created on first use: building an HTTP client loads TLS certificates, which is slow.
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout, transport=self._transport,
                                             headers={"User-Agent": USER_AGENT})
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    async def _arxiv(self, query: str, limit: int) -> list[Paper]:
        words = re.findall(r"[\w-]+", query)[:8]
        if not words:
            return []
        r = await self._http.get(ARXIV_URL, params={
            "search_query": " AND ".join(f"all:{w}" for w in words), "sortBy": "submittedDate",
            "sortOrder": "descending", "max_results": limit})
        r.raise_for_status()
        papers = []
        for entry in ET.fromstring(r.text).findall("a:entry", ATOM):
            text = lambda tag: " ".join((entry.findtext(tag, "", ATOM) or "").split())
            papers.append(Paper(
                title=text("a:title"), date=text("a:published")[:10],
                authors=tuple(" ".join((a.findtext("a:name", "", ATOM) or "").split())
                              for a in entry.findall("a:author", ATOM)),
                url=text("a:id"), venue="arXiv", abstract=text("a:summary"), source="arXiv"))
        return papers

    async def _semantic_scholar(self, query: str, limit: int) -> list[Paper]:
        r = await self._http.get(S2_URL, params={
            "query": query, "limit": limit,
            "fields": "title,year,publicationDate,authors,url,venue,abstract"})
        r.raise_for_status()
        papers = []
        for p in r.json().get("data", []):
            papers.append(Paper(
                title=" ".join((p.get("title") or "").split()),
                date=p.get("publicationDate") or (str(p["year"]) if p.get("year") else ""),
                authors=tuple(a.get("name", "") for a in p.get("authors") or []),
                url=p.get("url") or "", venue=p.get("venue") or "",
                abstract=" ".join((p.get("abstract") or "").split()), source="Semantic Scholar"))
        return papers

    async def search(self, query: str, limit: int = 10) -> tuple[list[Paper], list[str]]:
        """Returns (papers newest first, notes about sources that failed)."""
        limit = max(1, min(limit, 25))
        results = await asyncio.gather(self._arxiv(query, limit), self._semantic_scholar(query, limit),
                                       return_exceptions=True)
        papers: dict[str, Paper] = {}
        notes = []
        for name, result in zip(("arXiv", "Semantic Scholar"), results):
            if isinstance(result, Exception):
                notes.append(f"{name} unavailable ({type(result).__name__})")
                continue
            for paper in result:
                if paper.title and _norm(paper.title) not in papers:
                    papers[_norm(paper.title)] = paper
        ordered = sorted(papers.values(), key=lambda p: p.date or "", reverse=True)
        return ordered[: limit * 2], notes


def format_results(query: str, papers: list[Paper], notes: list[str], with_abstracts: bool = True) -> str:
    head = f"Checked {len(papers)} papers for \"{query}\" (arXiv, Semantic Scholar), newest first."
    if notes:
        head += " Note: " + "; ".join(notes) + "."
    if not papers:
        return head + "\nNo papers found."
    lines = [head]
    for p in papers:
        lines.append(p.line())
        if with_abstracts and p.abstract:
            lines.append(f"  {p.abstract[:400]}")
    return "\n".join(lines)


def build(search: PaperSearch) -> PluginManifest:
    async def papers_search(args: dict) -> str:
        query = str(args.get("query", "")).strip()
        if not query:
            return "Give a search query."
        papers, notes = await search.search(query, int(args.get("limit") or 10))
        return format_results(query, papers, notes)

    return PluginManifest(
        name="papers",
        description="Paper search on arXiv and Semantic Scholar, newest first (free, read-only).",
        agents=("research",),
        tools=(ToolSpec(
            "papers_search",
            "Search research papers on arXiv and Semantic Scholar. Results come newest first with dates, "
            "authors, links and short abstracts.",
            {"type": "object", "properties": {
                "query": {"type": "string", "description": "Keywords, e.g. layout-preserving document translation"},
                "limit": {"type": "integer", "description": "Papers per source, up to 25"}},
             "required": ["query"], "additionalProperties": False},
            papers_search),),
    )
