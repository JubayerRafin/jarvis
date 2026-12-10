"""Files and notes: extraction, summary, search, folders, approval-gated delete."""

import io
import json
import zipfile

import pytest
from pypdf import PdfWriter
from telegram.ext import MessageHandler

from jarvis.boss.telegram_bot import TelegramNotifier, build_application
from jarvis.files.library import extract_text, safe_name
from tests.conftest import spend
from tests.fakes import text_response


def docx(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml",
                    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                    f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>")
    return buf.getvalue()


def blank_pdf() -> bytes:
    writer, buf = PdfWriter(), io.BytesIO()
    writer.add_blank_page(width=200, height=200)
    writer.write(buf)
    return buf.getvalue()


def summary(text="A paper draft on layout-preserving translation.", folder="paper", tags=("transformx", "draft")):
    return text_response(json.dumps({"summary": text, "folder": folder, "tags": list(tags)}))


def test_extraction():
    assert extract_text("notes.md", b"# Title\nhello") == "# Title\nhello"
    assert extract_text("draft.docx", docx("Layout matters")) == "Layout matters"
    assert extract_text("scan.pdf", blank_pdf()) == ""
    assert extract_text("photo.png", b"\x89PNG") == ""
    assert extract_text("broken.docx", b"not a zip") == ""
    assert safe_name("../../etc/pass wd?.txt") == "pass wd_.txt"


async def test_off_until_approved(services):
    assert "plugin_approve files read" in await services.boss.files.ingest("a.txt", b"x")


async def test_ingest_summarise_search(services, backend):
    services.plugins.approve("files", "read")
    lib = services.boss.files
    backend.triage.append(summary())
    out = await lib.ingest("TransformX draft.docx", docx("We preserve layout when translating PPTX slides"),
                           caption="paper draft v2")
    assert out.startswith("📁 Saved #1 TransformX draft.docx in paper")
    assert "A paper draft on layout-preserving translation." in out and "Tags: transformx,draft" in out
    assert "paper draft v2" in backend.calls[0]["messages"][0]["content"]
    stored = lib.get(1)
    assert stored.folder == "paper" and (services.settings.data_path / "files").joinpath(
        "00001-TransformX draft.docx").read_bytes().startswith(b"PK")
    assert lib.search("translating slides").startswith("#1 TransformX draft.docx: We preserve layout when [translating]")
    assert services.memory.search("layout-preserving")[0].title == "File: TransformX draft.docx"
    assert lib.list().startswith("#1 [paper] TransformX draft.docx")
    assert lib.list("paper").startswith("#1") and lib.list("fiverr").startswith("No files")
    assert "Caption: paper draft v2" in lib.show(1)
    assert lib.move(1, "project") == "#1 moved to project." and lib.move(1, "nowhere").startswith("Folders")


async def test_files_without_text_or_budget(services, backend):
    services.plugins.approve("files", "read")
    lib = services.boss.files
    out = await lib.ingest("scan.pdf", blank_pdf())
    assert "no text found, stored only" in out and backend.calls == []
    spend(services.budget, 100.0)
    out = await lib.ingest("notes.txt", b"budget blocked notes about vector databases")
    assert "indexed" in out and "Tags" not in out
    assert "notes.txt" in lib.search("vector")
    services.settings.files.max_bytes = 10
    assert "larger than" in await lib.ingest("big.txt", b"x" * 100)


async def test_delete_needs_approval(services, backend):
    services.plugins.approve("files", "read")
    lib = services.boss.files
    backend.triage.append(summary())
    await lib.ingest("a.md", b"temporary notes about graphs")
    assert await lib.request_delete(1) == "Waiting for your approval."
    path = services.settings.data_path / "files" / "00001-a.md"
    assert path.exists()
    approval = services.approvals.pending()[0]
    assert "deleted" in await services.boss.decide(approval.id, True)
    assert not path.exists() and lib.get(1) is None and lib.search("graphs") == "No file mentions that."


def test_registered(services):
    app = build_application("123456789:" + "A" * 35, 42, services.boss, TelegramNotifier(42))
    handlers = [h for g in app.handlers.values() for h in g]
    assert {"files", "file", "file_search", "file_move", "file_delete"} <= {
        c for h in handlers for c in getattr(h, "commands", ())}
    assert sum(isinstance(h, MessageHandler) for h in handlers) == 2   # text and documents
    assert "files [off]" in services.boss.plugins_text()
