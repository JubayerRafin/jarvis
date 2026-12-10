import pytest

from jarvis.core.db import Database
from jarvis.core.queue import InvalidTransition, TaskNotFound, TaskQueue
from jarvis.core.router import TokenUsage


def test_create_stores_all_fields(db, clock):
    q = TaskQueue(db, clock)
    t = q.create("Write README", "Write the README.", owner_agent="general", priority=1,
                 tier="standard", kind="writing", deadline="2026-12-20", estimated_cost_usd=0.05)
    assert (t.id, t.status, t.owner_agent, t.priority, t.tier, t.deadline) == \
        (1, "queued", "general", 1, "standard", "2026-12-20")
    assert t.cost_usd == 0 and t.result is None and t.estimated_cost_usd == 0.05


def test_tasks_survive_restart(tmp_path, clock):
    path = tmp_path / "jarvis.db"
    db1 = Database(path); db1.migrate()
    q1 = TaskQueue(db1, clock)
    t = q1.create("Persist me", "x")
    q1.claim_next()
    q1.complete(t.id, "result text")
    db1.close()

    db2 = Database(path); db2.migrate()
    again = TaskQueue(db2, clock).get(t.id)
    assert again.status == "done" and again.result == "result text"
    db2.close()


def test_claim_order_priority_then_deadline_then_age(db, clock):
    q = TaskQueue(db, clock)
    low = q.create("low", "x", priority=3)
    normal_late = q.create("normal late", "x", priority=2, deadline="2027-01-30")
    normal_soon = q.create("normal soon", "x", priority=2, deadline="2026-12-15")
    normal_none = q.create("normal none", "x", priority=2)
    high = q.create("high", "x", priority=1)
    order = [q.claim_next().id for _ in range(5)]
    assert order == [high.id, normal_soon.id, normal_late.id, normal_none.id, low.id]
    assert q.claim_next() is None


def test_claim_marks_running_and_counts_attempts(db, clock):
    q = TaskQueue(db, clock)
    q.create("a", "x")
    t = q.claim_next()
    assert t.status == "running" and t.attempts == 1 and t.started_at


def test_invalid_transitions_rejected(db, clock):
    q = TaskQueue(db, clock)
    t = q.create("a", "x")
    q.claim_next()
    q.complete(t.id, "ok")
    with pytest.raises(InvalidTransition):
        q.transition(t.id, "running")
    with pytest.raises(ValueError):
        q.transition(t.id, "queued", cost_usd=0)  # not an updatable field


def test_cancel_while_running_discards_result(db, clock):
    q = TaskQueue(db, clock)
    t = q.create("a", "x")
    q.claim_next()
    q.cancel(t.id)
    with pytest.raises(InvalidTransition):
        q.complete(t.id, "late result")
    assert q.get(t.id).status == "cancelled"


def test_question_and_answer_requeues_with_context(db, clock):
    q = TaskQueue(db, clock)
    t = q.create("Plan trip", "Plan the trip.")
    q.claim_next()
    q.ask(t.id, "Which city?")
    q.set_question_message(t.id, 555)
    assert q.find_by_question_message(555).id == t.id
    answered = q.answer(t.id, "Seoul")
    assert answered.status == "queued" and answered.question is None
    assert "Q: Which city?" in answered.description and "A: Seoul" in answered.description


def test_recover_interrupted_requeues_running(db, clock):
    q = TaskQueue(db, clock)
    q.create("a", "x")
    t = q.claim_next()
    assert q.recover_interrupted() == [t.id]
    assert q.get(t.id).status == "queued"
    assert [e["event"] for e in q.events(t.id)][-1] == "queued"


def test_delete_keeps_spend_records(services):
    q, budget = services.queue, services.budget
    t = q.create("a", "x")
    budget.record_call(agent="general", purpose="task", requested_model="claude-haiku-5-5",
                       model="claude-haiku-5-5",
                       usage=TokenUsage(10, 10),
                       cost_usd=0.5, task_id=t.id)
    q.delete(t.id)
    with pytest.raises(TaskNotFound):
        q.get(t.id)
    assert budget.spent() == 0.5


def test_bad_priority_rejected(db, clock):
    with pytest.raises(ValueError):
        TaskQueue(db, clock).create("a", "x", priority=7)
