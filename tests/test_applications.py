"""Application helper: master CV, /apply, honesty check, delivery, job linkage."""

import json

import pytest

from jarvis.boss.telegram_bot import TelegramNotifier, build_application
from tests.conftest import spend
from tests.fakes import text_response, tool_response
from tests.github_fake import AI_NAME

CV = """Jubayer Hossain
Education: BSc Computer Science (2023-2027)
Projects: JARVIS multi-agent system (Python, SQLite, Telegram); TransformX document translation and PII redaction.
Skills: Python, NLP, SQL, Git, Linux."""

GOOD_CV = "Jubayer Hossain\nProjects first: TransformX (NLP, document translation), JARVIS (Python, SQLite).\nSkills: Python, NLP, SQL."
LETTER = "Dear Naver team,\nI build NLP systems in Python, such as TransformX for layout-preserving translation..."


def check(*claims):
    return text_response(json.dumps({"unsupported": list(claims)}))


@pytest.fixture
def ready(services):
    services.plugins.approve("applications", "read")
    services.plugins.approve("jobs", "read")
    services.jobs.set_profile("CS student in Seoul; wants NLP internships.")
    job, _ = services.jobs.save("Naver", "NLP Intern", url="https://careers.example/naver", deadline="2026-12-20")
    return services


def test_off_until_approved(services):
    with pytest.raises(ValueError, match="plugin_approve applications read"):
        services.boss.applications.cv()


def test_cv_and_apply_commands(ready):
    ap = ready.boss.applications
    assert "No master CV yet" in ap.cv()
    assert ap.apply("1") == "Save your master CV first with /cv."
    assert ap.cv(CV).startswith("Saved your master CV")
    assert ap.cv() == CV
    assert ap.apply("x").startswith("Usage")
    assert ap.apply("99") == "Job #99 not found. See /jobs."
    out = ap.apply("1 cover Mention my TransformX demo")
    assert out.startswith("📋 #1 queued for applications: a cover letter for Naver · sonnet-5-5")
    task = ready.queue.get(1)
    assert task.owner_agent == "applications" and task.tier == "standard"
    assert "Notes from the owner: Mention my TransformX demo" in task.description
    assert "a tailored CV and a cover letter" in ap.apply("1")
    assert "answers to the application questions" in ap.apply("1 answer Why Naver? (150 words)")


async def test_honest_documents_delivered_and_job_updated(ready, backend, notifier):
    ready.boss.applications.cv(CV)
    ready.boss.applications.apply("1 both")
    backend.work += [
        tool_response("master_cv", {}), tool_response("career_profile", {}), tool_response("job_details", {"job_id": 1}),
        tool_response("save_application_doc", {"kind": "cv", "job_id": 1, "title": "CV for Naver",
                                               "body": GOOD_CV + "\nAWS Certified Solutions Architect"}),
        tool_response("save_application_doc", {"kind": "cv", "job_id": 1, "title": "CV for Naver", "body": GOOD_CV}),
        tool_response("save_application_doc", {"kind": "cover_letter", "job_id": 1, "title": "Cover letter",
                                               "body": LETTER}),
        text_response("Drafted a tailored CV and cover letter. Strongest match: NLP projects. Gap: no internship yet."),
    ]
    backend.triage += [check("AWS Certified Solutions Architect"), check(), check()]   # fact checks
    await ready.pool.run_once()

    convo = backend.calls[-1]["messages"]
    assert "Education: BSc" in convo[2]["content"][0]["content"]                       # master CV read
    refused = convo[8]["content"][0]
    assert refused["is_error"] and "AWS Certified" in refused["content"]
    checks = [c for c in backend.calls if "format" in (c.get("output_config") or {})]
    assert len(checks) == 3 and all(c["model"] == "claude-haiku-5-5" for c in checks)
    assert "ONLY true facts" in checks[0]["messages"][0]["content"]

    docs = ready.drafts.recent(channel="applications")
    assert [(d.kind, d.job_id) for d in docs] == [("cover_letter", 1), ("cv", 1)]
    assert notifier.texts.count(GOOD_CV) == 1 and LETTER in notifier.texts
    header = next(t for t in notifier.texts if t.startswith("📄 Tailored CV draft"))
    assert "for Naver · NLP Intern" in header and "send it yourself" in header
    job = ready.jobs.store.get(1)
    assert job.status == "applying" and "Cover letter draft #2" in job.notes
    assert len(ready.scheduler.pending("reminder")) == 2                           # deadline reminders kept
    assert "#2 [cover_letter · draft] Cover letter · Naver · NLP Intern" in ready.boss.applications.docs("1")
    assert "never submit" in backend.calls[0]["system"]


async def test_ai_mentions_refused_without_a_check(ready, backend):
    ready.boss.applications.cv(CV)
    draft, message = await ready.applications_helper.save(
        "cover_letter", "Letter", "This letter was written by " + AI_NAME, job_id=1, task_id=None)
    assert draft is None and "AI mention" in message and backend.calls == []


async def test_budget_block_stops_saving(ready, backend):
    ready.boss.applications.cv(CV)
    spend(ready.budget, 100.0)
    draft, message = await ready.applications_helper.save("cv", "CV", GOOD_CV, job_id=1, task_id=None)
    assert draft is None and "cap" in message


async def test_drafts_can_be_shown_again(ready, backend, notifier):
    ready.boss.applications.cv(CV)
    backend.triage.append(check())
    draft, _ = await ready.applications_helper.save("answer", "Why Naver", "Because of the NLP team.", job_id=None,
                                                     task_id=None)
    await ready.boss.fiverr.show(draft.id)
    assert notifier.texts[-1] == "Because of the NLP team."


def test_registered(ready):
    app = build_application("123456789:" + "A" * 35, 42, ready.boss, TelegramNotifier(42))
    commands = {c for g in app.handlers.values() for h in g for c in getattr(h, "commands", ())}
    assert {"cv", "apply", "app_docs"} <= commands
    assert "applications [read]" in ready.boss.plugins_text()
