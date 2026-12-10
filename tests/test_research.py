"""Research team: paper search, web search pricing, parallel readers, approvals."""

import json
from types import SimpleNamespace as NS

import httpx
import pytest

from jarvis.app import build_services
from jarvis.core.llm import LLMClient
from jarvis.core.router import ModelRouter
from jarvis.research.papers import PaperSearch
from tests.fakes import FakeNotifier, text_response, tool_response, triage_json, usage

ARXIV_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry><id>http://arxiv.org/abs/2611.00001v1</id><published>2026-11-20T00:00:00Z</published>
    <title>Layout-Preserving Translation of
      Office Documents</title><summary>We translate DOCX and PPTX while keeping layout.</summary>
    <author><name>A. Kim</name></author><author><name>B. Lee</name></author></entry>
  <entry><id>http://arxiv.org/abs/2503.00002v2</id><published>2025-03-02T00:00:00Z</published>
    <title>PII Redaction in Scanned PDFs</title><summary>Redaction pipeline.</summary>
    <author><name>C. Park</name></author></entry>
</feed>"""

S2_JSON = {"data": [
    {"title": "Layout-preserving translation of office documents", "publicationDate": "2026-11-21",
     "year": 2026, "authors": [{"name": "A. Kim"}], "url": "https://s2/1", "venue": "EMNLP", "abstract": "dup"},
    {"title": "Document Image Translation Survey", "publicationDate": None, "year": 2024,
     "authors": [{"name": "D. Choi"}], "url": "https://s2/2", "venue": "ACL", "abstract": "A survey."},
]}


def paper_transport(s2_status=200):
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.host == "export.arxiv.org":
            assert request.url.params["sortBy"] == "submittedDate"
            return httpx.Response(200, text=ARXIV_XML)
        if s2_status != 200:
            return httpx.Response(s2_status, json={"message": "Too Many Requests"})
        return httpx.Response(200, json=S2_JSON)
    return httpx.MockTransport(handle)


async def test_paper_search_merges_dedupes_and_sorts_newest_first():
    search = PaperSearch(transport=paper_transport())
    papers, notes = await search.search("layout preserving translation")
    assert notes == []
    assert [p.date for p in papers] == ["2026-11-20", "2025-03-02", "2024"]
    assert papers[0].title == "Layout-Preserving Translation of Office Documents"   # duplicate dropped
    assert papers[0].authors == ("A. Kim", "B. Lee")


async def test_paper_search_survives_a_failing_source():
    papers, notes = await PaperSearch(transport=paper_transport(s2_status=429)).search("redaction")
    assert len(papers) == 2 and notes == ["Semantic Scholar unavailable (HTTPStatusError)"]


class Backend:
    """Answers the research lead and the readers from separate scripts."""

    def __init__(self):
        self.calls, self.lead, self.reader = [], [], []

    async def create(self, *, fallback=None, **kwargs):
        self.calls.append({"fallback": fallback, **kwargs})
        is_reader = "research reader" in (kwargs.get("system") or "")
        queue = self.reader if is_reader else self.lead
        item = queue.pop(0)
        return item(kwargs) if callable(item) else item


def search_response(text, searches=2, model="claude-haiku-5-5", stop="end_turn", container=None):
    u = usage(input_tokens=3000, output_tokens=300)
    u.server_tool_use = NS(web_search_requests=searches)
    blocks = [NS(type="server_tool_use", id="srv_1", name="web_search", input={"query": "x"}),
              NS(type="web_search_tool_result", tool_use_id="srv_1", content=[]),
              NS(type="text", text=text)]
    return NS(content=blocks, usage=u, model=model, stop_reason=stop,
              container=NS(id=container) if container else None)


@pytest.fixture
def backend2():
    return Backend()


@pytest.fixture
def svc(settings, backend2, clock):
    s = build_services(settings, backend2, FakeNotifier(), now=clock, papers_transport=paper_transport())
    yield s
    s.db.close()


def names(svc, worker):
    tools, _, _ = svc.pool.workers[worker]._tools(svc.ctx)
    return [t["name"] for t in tools]


def test_search_tools_follow_approvals(svc):
    assert "delegate_research" in names(svc, "research")
    assert not {"web_search", "web_fetch", "papers_search"} & set(names(svc, "research"))
    svc.plugins.approve("web", "read")
    svc.plugins.approve("papers", "read")
    tools, _, _ = svc.pool.workers["research"]._tools(svc.ctx)
    web = next(t for t in tools if t["name"] == "web_search")
    assert web == {"type": "web_search_20260318", "name": "web_search", "max_uses": 5}
    assert "papers_search" in names(svc, "research")
    for other in ("general", "schedule", "github"):
        assert not {"web_search", "web_fetch", "papers_search"} & set(names(svc, other))


async def test_search_cost_is_charged(svc):
    llm, router = svc.llm, svc.router
    llm.backend.reader.append(search_response("findings", searches=3))
    res = await llm.call(tier="cheap", system="research reader", agent="research", purpose="reader",
                         messages=[{"role": "user", "content": "q"}],
                         tools=[{"type": "web_search_20260318", "name": "web_search", "max_uses": 5}])
    token_cost = router.cost("claude-haiku-5-5", res.usage)
    assert res.searches == 3 and res.cost_usd == pytest.approx(token_cost + 0.03)
    assert svc.budget.spent() == pytest.approx(token_cost + 0.03)


async def test_worst_case_includes_possible_searches(svc):
    from jarvis.core.budget import BudgetBlocked
    from tests.conftest import spend
    spend(svc.budget, 97.97)      # $0.03 below the essential reserve floor
    with pytest.raises(BudgetBlocked):
        await svc.llm.call(tier="cheap", messages=[{"role": "user", "content": "q"}], agent="research",
                           purpose="reader",
                           tools=[{"type": "web_search_20260318", "name": "web_search", "max_uses": 5}])


async def test_delegate_needs_an_approved_search_plugin(svc, backend2):
    svc.queue.create("Research", "Compare vector databases", owner_agent="research", tier="standard")
    backend2.lead.append(tool_response("delegate_research", {"questions": ["a", "b"]}, model="claude-sonnet-5-5"))
    backend2.lead.append(text_response("Cannot search yet: approve /plugin_approve web read.", model="claude-sonnet-5-5"))
    await svc.pool.run_once()
    result = backend2.calls[1]["messages"][-1]["content"][0]
    assert result["is_error"] and "/plugin_approve web read" in result["content"]
    assert backend2.reader == []


async def test_parallel_readers_and_cited_report(svc, backend2):
    svc.plugins.approve("web", "read")
    svc.plugins.approve("papers", "read")
    svc.queue.create("Vector DBs", "Compare open-source vector databases", owner_agent="research",
                     tier="standard")
    qs = ["Which open-source vector DBs are most used in 2026?", "How do they compare on speed?",
          "Which are easiest to self-host?", "extra question beyond the limit"]
    backend2.lead.append(tool_response("delegate_research", {"questions": qs}, model="claude-sonnet-5-5"))
    backend2.lead.append(text_response("Answer...\nSources:\n1. https://a", model="claude-sonnet-5-5"))
    # Reader 1 pauses once (server-side search loop) and must resume with the same container.
    backend2.reader += [search_response("", stop="pause_turn", container="cont_1"),
                        search_response("- Popular: A, B [https://a]"),
                        search_response("- Speed: A fastest [https://b]"),
                        search_response("- Self-host: B easiest [https://c]")]
    await svc.pool.run_once()

    task = svc.queue.get(1)
    assert task.status == "done" and task.result.startswith("Answer...")
    reader_calls = [c for c in backend2.calls if "research reader" in (c.get("system") or "")]
    assert len(reader_calls) == 4                      # 3 readers (capped) + 1 resume
    assert all(c["model"] == "claude-haiku-5-5" for c in reader_calls)
    assert any(c.get("container") == "cont_1" for c in reader_calls)
    tool_names = {t["name"] for t in reader_calls[0]["tools"]}
    assert tool_names == {"web_search", "web_fetch", "papers_search"}
    report_input = backend2.calls[-1]["messages"][-1]["content"][0]["content"]
    assert report_input.count("Sub-question") == 3 and "extra question" not in report_input
    assert "Self-host: B easiest" in report_input
    assert set(task.models_used.split(",")) == {"claude-sonnet-5-5", "claude-haiku-5-5"}
    assert {r["name"] for r in svc.budget.breakdown()["by_agent"]} == {"research"}


async def test_reader_uses_paper_search(svc, backend2):
    svc.plugins.approve("papers", "read")
    svc.queue.create("Novelty", "Is layout-preserving PPTX translation new?", owner_agent="research",
                     tier="standard")
    backend2.lead.append(tool_response("delegate_research", {"questions": ["prior work"]}, model="claude-sonnet-5-5"))
    backend2.lead.append(text_response("Prior work exists: Kim 2026.", model="claude-sonnet-5-5"))
    backend2.reader.append(tool_response("papers_search", {"query": "layout preserving translation"}))
    backend2.reader.append(text_response("- Kim et al. 2026 [http://arxiv.org/abs/2611.00001v1]"))
    await svc.pool.run_once()
    paper_result = [c for c in backend2.calls if "research reader" in (c.get("system") or "")][1]
    content = paper_result["messages"][-1]["content"][0]["content"]
    assert content.startswith("Checked 3 papers") and "[2026-11-20] Layout-Preserving" in content


async def test_estimate_includes_readers_and_asks_when_high(svc, backend2):
    svc.settings.budget.ask_above_usd = 0.08
    svc.queue.create("Big research", "x", owner_agent="research", tier="standard")
    worker = svc.pool.workers["research"]
    extra = worker.extra_cost_estimate(svc.queue.get(1), svc.ctx)
    assert extra == pytest.approx(3 * svc.router.estimate_task_cost("cheap", 3000) + 0.09)
    await svc.pool.run_once()
    assert svc.queue.get(1).status == "awaiting_approval" and backend2.calls == []


async def test_triage_routes_research_to_sonnet(svc, backend2):
    backend2.lead.append(text_response(triage_json(kind="research", agent="research", title="Research X")))
    await svc.boss.handle_message("research the best open-source OCR engines")
    task = svc.queue.get(1)
    assert task.owner_agent == "research" and task.tier == "standard"


async def test_papers_command(svc):
    with pytest.raises(ValueError, match="plugin_approve papers read"):
        await svc.boss.research.papers("redaction")
    svc.plugins.approve("papers", "read")
    out = await svc.boss.research.papers("redaction")
    assert out.startswith("Checked 3 papers") and "PII Redaction" in out
    assert "Usage" in await svc.boss.research.papers(" ")
