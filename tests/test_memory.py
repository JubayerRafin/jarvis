import pytest

from jarvis.core.memory import Memory


@pytest.fixture
def memory(db, clock):
    return Memory(db, clock)


def test_add_and_search(memory):
    memory.add("project", "TransformX", "Layout-preserving document translation and PII redaction.")
    memory.add("preference", "Reports", "Keep reports short and priced per task.")
    hits = memory.search("translation of documents")
    assert [n.title for n in hits] == ["TransformX"]


def test_search_handles_odd_input(memory):
    memory.add("fact", "Budget", "Cap is 100 dollars per month")
    assert memory.search("") == []
    assert memory.search('"AND (OR) NEAR*') == []
    assert memory.search("budget?!") [0].title == "Budget"


def test_delete_removes_from_index(memory):
    note = memory.add("fact", "Temp", "remove me later")
    assert memory.delete(note.id)
    assert memory.search("remove") == []
    assert not memory.delete(note.id)


def test_context_is_trimmed(memory):
    for i in range(10):
        memory.add("fact", f"Paper {i}", "transformer paper " * 50)
    ctx = memory.context_for("paper", limit=10, max_chars=500)
    assert 0 < len(ctx) <= 500 + 10


def test_kind_validated(memory):
    with pytest.raises(ValueError):
        memory.add("secret", "x", "y")
