"""Study and internship prep: prep packs, practice interviews, study plans in the calendar."""

import pytest

from jarvis.boss.telegram_bot import TelegramNotifier, build_application
from tests.fakes import text_response, tool_response


@pytest.fixture
def ready(services):
    for p in ("prep", "jobs", "applications"):
        services.plugins.approve(p, "read")
    services.applications_helper.set_master_cv("BSc CS. Projects: TransformX (NLP), JARVIS (Python).")
    services.jobs.save("Naver", "NLP Intern", deadline="2026-12-20")
    return services


def test_commands(services, ready):
    pc = ready.boss.prep
    assert pc.prep("x").startswith("Usage")
    with pytest.raises(ValueError, match="not found"):
        pc.prep("99")
    assert pc.prep("1 focus on PyTorch").startswith("📋 #1 queued for coach: Interview prep: NLP Intern at Naver")
    assert "focus on PyTorch" in ready.queue.get(1).description
    out = pc.practice("1 3")
    assert "Practice interview: Naver" in out and "Answer each question by replying" in out
    assert "Ask 3 questions" in ready.queue.get(2).description
    assert "the topic: system design" in (pc.practice("system design") and ready.queue.get(3).description)
    assert "Ask 5 questions" in ready.queue.get(3).description
    assert pc.study_plan("ab").startswith("Usage")


def test_off_until_approved(services):
    with pytest.raises(ValueError, match="plugin_approve prep read"):
        services.boss.prep.study_plan("learn PyTorch by March, 5h/week")


async def test_prep_pack(ready, backend, notifier):
    ready.boss.prep.prep("1")
    backend.work += [tool_response("master_cv", {}), tool_response("job_details", {"job_id": 1}),
                     tool_response("save_prep_pack", {"title": "Naver NLP Intern prep",
                                                      "body": "Q1: Explain attention.\nOutline: from TransformX..."}),
                     text_response("Prep pack sent.")]
    await ready.pool.run_once()
    assert notifier.texts[-3].startswith("🎯 Naver NLP Intern prep (saved as note")
    assert notifier.texts[-2].startswith("Q1: Explain attention.")
    assert ready.memory.search("attention")[0].title == "Naver NLP Intern prep"


async def test_practice_round_trip(ready, backend, notifier):
    ready.boss.prep.practice("1 2")
    backend.work.append(tool_response("ask_user", {"question": "Q1: How does TransformX keep layout?"}))
    await ready.pool.run_once()
    question = notifier.last
    assert question["text"].startswith("❓ #1 Q1: How does TransformX keep layout?")
    await ready.boss.handle_message("We map text runs back to their boxes.", reply_to_message_id=question["id"])
    task = ready.queue.get(1)
    assert task.status == "queued" and "A: We map text runs back" in task.description
    backend.work.append(tool_response("ask_user", {"question": "Good: concrete. Add how you test it. Q2: Why Naver?"}))
    await ready.pool.run_once()
    assert "Q2: Why Naver?" in notifier.last["text"]
    assert "A: We map text runs back" in backend.calls[-1]["messages"][0]["content"]


async def test_study_plan_adds_sessions(ready, backend):
    ready.schedule.add_event("Lab meeting", "2026-12-14 19:00", "2026-12-14 20:00")
    ready.boss.prep.study_plan("PyTorch basics by January, 4h/week")
    backend.work += [tool_response("list_week", {}),
                     tool_response("add_study_session", {"title": "PyTorch tensors", "start": "2026-12-14 19:30"}),
                     tool_response("add_study_session", {"title": "Autograd", "start": "2026-12-16 20:00",
                                                         "end": "2026-12-16 21:30"}),
                     text_response("Plan ready: 2 sessions added.")]
    await ready.pool.run_once()
    titles = [e.title for e in ready.schedule.agenda(14) if e.category == "study"]
    assert titles == ["Study: PyTorch tensors", "Study: Autograd"]
    convo = backend.calls[-1]["messages"]
    assert "Lab meeting" in convo[2]["content"][0]["content"]
    assert "It overlaps: #2" in convo[4]["content"][0]["content"]   # #1 is the job deadline


def test_registered(services):
    app = build_application("123456789:" + "A" * 35, 42, services.boss, TelegramNotifier(42))
    assert {"prep", "practice", "study_plan"} <= {c for g in app.handlers.values() for h in g
                                                  for c in getattr(h, "commands", ())}
    assert "prep [off]" in services.boss.plugins_text()
