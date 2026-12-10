import pytest

from jarvis.core.approval import ActionSpec, ApprovalError, ApprovalGate, Risk


@pytest.fixture
def gate(db, clock):
    return ApprovalGate(db, expiry_hours=24, now=clock)


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, payload):
        self.calls.append(payload)
        return f"did {payload}"


@pytest.mark.parametrize("risk", [Risk.OUTWARD, Risk.IRREVERSIBLE, Risk.SPEND])
async def test_risky_actions_wait_for_approval(gate, risk):
    handler = Recorder()
    gate.register(ActionSpec("act", risk, "risky", handler))
    res = await gate.submit("act", {"x": 1}, summary="Do it", requested_by="test")
    assert not res.executed and handler.calls == []
    assert res.approval.status == "pending"
    assert [a.id for a in gate.pending()] == [res.approval.id]


async def test_safe_actions_run_immediately(gate):
    handler = Recorder()
    gate.register(ActionSpec("read", Risk.READ_ONLY, "safe", handler))
    res = await gate.submit("read", {"q": 1}, summary="read", requested_by="test")
    assert res.executed and handler.calls == [{"q": 1}]
    assert gate.pending() == []


async def test_approve_runs_exactly_once(gate):
    handler = Recorder()
    gate.register(ActionSpec("send", Risk.OUTWARD, "send", handler))
    res = await gate.submit("send", {"to": "x"}, summary="send", requested_by="test")
    approval, outcome = await gate.decide(res.approval.id, approve=True)
    assert approval.status == "executed" and handler.calls == [{"to": "x"}]
    with pytest.raises(ApprovalError):
        await gate.decide(res.approval.id, approve=True)
    assert len(handler.calls) == 1


async def test_reject_never_runs(gate):
    handler, on_reject = Recorder(), Recorder()
    gate.register(ActionSpec("delete", Risk.IRREVERSIBLE, "del", handler, on_reject=on_reject))
    res = await gate.submit("delete", {"id": 3}, summary="del", requested_by="test")
    approval, _ = await gate.decide(res.approval.id, approve=False)
    assert approval.status == "rejected"
    assert handler.calls == [] and on_reject.calls == [{"id": 3}]


async def test_expired_approval_cannot_run(gate, clock):
    handler = Recorder()
    gate.register(ActionSpec("send", Risk.OUTWARD, "send", handler))
    res = await gate.submit("send", {}, summary="send", requested_by="test")
    clock.advance(hours=25)
    with pytest.raises(ApprovalError, match="expired"):
        await gate.decide(res.approval.id, approve=True)
    assert handler.calls == [] and gate.get(res.approval.id).status == "expired"


async def test_failed_action_is_reported(gate):
    def boom(_):
        raise RuntimeError("disk full")
    gate.register(ActionSpec("delete", Risk.IRREVERSIBLE, "del", boom))
    res = await gate.submit("delete", {}, summary="del", requested_by="test")
    approval, outcome = await gate.decide(res.approval.id, approve=True)
    assert approval.status == "failed" and "disk full" in outcome


async def test_unknown_action_rejected(gate):
    with pytest.raises(ApprovalError):
        await gate.submit("nope", {}, summary="x", requested_by="test")
