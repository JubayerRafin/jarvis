import pytest

from jarvis.core.approval import ApprovalGate, Risk
from jarvis.plugins.registry import PluginError, PluginManifest, PluginRegistry, ToolSpec

SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}


@pytest.fixture
def registry(db, clock):
    gate = ApprovalGate(db, now=clock)
    reg = PluginRegistry(db, gate, clock)
    reg.register(PluginManifest("notes_sync", "demo", (
        ToolSpec("notes_read", "read", SCHEMA, lambda _: "data"),
        ToolSpec("notes_write", "write", SCHEMA, lambda _: "written", write=True),
    )))
    return reg


def names(reg):
    return sorted(t.name for _, t in reg.available_tools())


def test_disabled_until_approved(registry):
    assert names(registry) == []


def test_read_first_then_write(registry):
    with pytest.raises(PluginError, match="read access"):
        registry.approve("notes_sync", "write")
    registry.approve("notes_sync", "read")
    assert names(registry) == ["notes_read"]
    registry.approve("notes_sync", "write")
    assert names(registry) == ["notes_read", "notes_write"]


def test_write_tools_go_through_approval_gate(registry):
    spec = registry.approvals.spec(PluginRegistry.action_name("notes_sync", "notes_write"))
    assert spec.risk == Risk.OUTWARD


def test_revoke(registry):
    registry.approve("notes_sync", "read")
    registry.revoke("notes_sync")
    assert names(registry) == []


def test_unknown_plugin(registry):
    with pytest.raises(PluginError):
        registry.approve("ghost", "read")
