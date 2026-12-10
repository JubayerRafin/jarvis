"""Files and notes (Phase 4 plug-in): documents sent to the bot are stored on
the server, their text is extracted and indexed for full-text search, and the
cheap model writes a short summary with a folder and tags. The summary also
goes to memory, so /search and the agents find it.

Supported text: PDF, DOCX, PPTX, and plain text formats (txt, md, csv, json,
py, ...). Other files are stored and listed but not searchable.
Off until /plugin_approve files read. Deleting a file needs approval.
"""

from __future__ import annotations

import io
import json
import logging
import re
import zipfile
from dataclasses import dataclass, fields
from datetime import datetime
from pathlib import Path
from typing import Callable
from xml.etree import ElementTree as ET

from ..core.approval import ActionSpec, ApprovalGate, Risk
from ..core.budget import BudgetBlocked
from ..core.db import Database
from ..plugins.registry import PluginManifest, PluginRegistry
from ..schedule.calendar import CATEGORIES
from ..timeutil import iso, utcnow
from ..workers.base import WorkerContext

log = logging.getLogger(__name__)

TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".yaml", ".yml", ".toml", ".py", ".js",
                 ".ts", ".java", ".c", ".cpp", ".h", ".go", ".rs", ".rb", ".sh", ".sql", ".html", ".css", ".tex",
                 ".bib", ".ini", ".cfg", ".log", ".rst"}
FOLDERS = CATEGORIES   # project, paper, fiverr, internship, study, personal, other

SUMMARY_PROMPT = """Summarise this document for {owner}'s personal files.
File name: {name}
Owner's caption: {caption}

Text (may be cut off):
{text}

Give a 2-4 line summary of what it is and the key points, pick the best folder, and up to 5 short tags."""

SUMMARY_FORMAT = {"type": "json_schema", "schema": {
    "type": "object",
    "properties": {"summary": {"type": "string"}, "folder": {"type": "string", "enum": list(FOLDERS)},
                   "tags": {"type": "array", "items": {"type": "string"}}},
    "required": ["summary", "folder", "tags"], "additionalProperties": False}}


def manifest() -> PluginManifest:
    return PluginManifest(name="files", description="Documents you send to the bot: stored, summarised, searchable.")


def _office_text(data: bytes, member_prefix: str, tag: str) -> str:
    parts = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = sorted(n for n in zf.namelist() if n.startswith(member_prefix) and n.endswith(".xml"))
        for name in names:
            root = ET.fromstring(zf.read(name))
            parts.append(" ".join(el.text or "" for el in root.iter() if el.tag.endswith(tag)))
    return "\n".join(p for p in parts if p.strip())


def extract_text(name: str, data: bytes) -> str:
    """Best-effort text extraction. Returns '' when there is no text to read."""
    suffix = Path(name).suffix.lower()
    try:
        if suffix in TEXT_SUFFIXES:
            return data.decode("utf-8", errors="replace")
        if suffix == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(data))
            return "\n".join((page.extract_text() or "") for page in reader.pages[:200])
        if suffix == ".docx":
            return _office_text(data, "word/document", "}t")
        if suffix == ".pptx":
            return _office_text(data, "ppt/slides/slide", "}t")
    except Exception:
        log.warning("text extraction failed", extra={"file": name}, exc_info=True)
    return ""


def safe_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "_", Path(name).name).strip(" .") or "file"
    return cleaned[:120]


@dataclass
class StoredFile:
    id: int
    name: str
    path: str
    size: int
    folder: str
    tags: str
    caption: str
    text_chars: int
    summary: str
    note_id: int | None
    status: str
    created_at: str


class FileLibrary:
    def __init__(self, ctx: WorkerContext, db: Database, plugins: PluginRegistry, root: Path,
                 now: Callable[[], datetime] = utcnow) -> None:
        self.ctx = ctx
        self.db = db
        self.plugins = plugins
        self.root = root
        self._now = now

    @property
    def cfg(self):
        return self.ctx.settings.files

    def _row(self, row) -> StoredFile | None:
        return StoredFile(**{f.name: row[f.name] for f in fields(StoredFile)}) if row else None

    def get(self, file_id: int) -> StoredFile | None:
        return self._row(self.db.query_one("SELECT * FROM files WHERE id = ? AND status = 'active'", (file_id,)))

    def problem(self) -> str | None:
        if not self.plugins.is_approved("files", "read"):
            return "Files are off. Turn them on with /plugin_approve files read, then send the file again."
        return None

    async def ingest(self, name: str, data: bytes, caption: str = "") -> str:
        problem = self.problem()
        if problem:
            return problem
        if len(data) > self.cfg.max_bytes:
            return f"That file is larger than {self.cfg.max_bytes // 1_000_000} MB."
        name = safe_name(name)
        text = extract_text(name, data)
        now = iso(self._now())
        cur = self.db.execute("INSERT INTO files (name, path, size, caption, text_chars, created_at) VALUES (?,?,?,?,?,?)",
                              (name, "", len(data), caption.strip()[:500], len(text), now))
        file_id = cur.lastrowid
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / f"{file_id:05d}-{name}"
        path.write_bytes(data)
        summary, folder, tags = await self._summarise(name, caption, text)
        note = None
        if summary:
            note = self.ctx.memory.add("fact", f"File: {name}", f"{summary}\n(/file {file_id})", tags=f"file,{tags}")
        self.db.execute("UPDATE files SET path = ?, folder = ?, tags = ?, summary = ?, note_id = ? WHERE id = ?",
                        (str(path), folder, tags, summary, note.id if note else None, file_id))
        if text.strip():
            self.db.execute("INSERT INTO files_fts (file_id, name, body, tags) VALUES (?,?,?,?)",
                            (file_id, name, text, tags))
        found = f"{len(text):,} characters of text indexed" if text.strip() else "no text found, stored only"
        lines = [f"📁 Saved #{file_id} {name} in {folder} ({len(data) / 1024:.0f} KB, {found})."]
        if summary:
            lines.append(summary)
        if tags:
            lines.append(f"Tags: {tags}")
        return "\n".join(lines)

    async def _summarise(self, name: str, caption: str, text: str) -> tuple[str, str, str]:
        if not self.cfg.summarize or not text.strip():
            return "", "other", ""
        prompt = SUMMARY_PROMPT.format(owner=self.ctx.settings.app.owner_name, name=name,
                                       caption=caption or "none", text=text[: self.cfg.summary_chars])
        try:
            res = await self.ctx.llm.call(tier=self.ctx.router.tier_for_role("files", "summarizer", default="cheap"),
                                          messages=[{"role": "user", "content": prompt}],
                                          output_format=SUMMARY_FORMAT, agent="files", purpose="summary")
            data = json.loads(res.text)
        except BudgetBlocked:
            return "", "other", ""
        except Exception:
            log.warning("file summary failed", exc_info=True)
            return "", "other", ""
        tags = ",".join(re.sub(r"[^\w -]", "", t).strip().lower() for t in data.get("tags", [])[:5] if t.strip())
        folder = data.get("folder") if data.get("folder") in FOLDERS else "other"
        return str(data.get("summary", "")).strip(), folder, tags

    def list(self, folder: str = "") -> str:
        if folder and folder not in FOLDERS:
            return f"Folders: {', '.join(FOLDERS)}"
        if folder:
            rows = self.db.query("SELECT * FROM files WHERE status = 'active' AND folder = ? ORDER BY id DESC LIMIT 30",
                                 (folder,))
        else:
            rows = self.db.query("SELECT * FROM files WHERE status = 'active' ORDER BY id DESC LIMIT 30")
        files = [self._row(r) for r in rows]
        if not files:
            return "No files yet. Send a document to the bot to save it."
        return "\n".join(f"#{f.id} [{f.folder}] {f.name} · {f.created_at[:10]}" for f in files)

    def show(self, file_id: int) -> str:
        f = self.get(file_id)
        if f is None:
            return f"File #{file_id} not found."
        lines = [f"📁 #{f.id} {f.name} · {f.folder} · {f.size / 1024:.0f} KB · {f.created_at[:10]}"]
        if f.caption:
            lines.append(f"Caption: {f.caption}")
        lines.append(f.summary or "(no summary)")
        if f.tags:
            lines.append(f"Tags: {f.tags}")
        return "\n".join(lines)

    def search(self, query: str) -> str:
        words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 1][:10]
        if not words:
            return "Usage: /file_search <words>"
        rows = self.db.query(
            "SELECT files_fts.file_id AS file_id, files_fts.name AS name, snippet(files_fts, 2, '[', ']', ' … ', 12) AS snip FROM files_fts"
            " JOIN files ON files.id = files_fts.file_id WHERE files_fts MATCH ? AND files.status = 'active'"
            " ORDER BY bm25(files_fts) LIMIT 8", (" OR ".join(f'"{w}"' for w in words),))
        if not rows:
            return "No file mentions that."
        return "\n".join(f"#{r['file_id']} {r['name']}: {' '.join(r['snip'].split())}" for r in rows)

    def move(self, file_id: int, folder: str) -> str:
        if folder not in FOLDERS:
            return f"Folders: {', '.join(FOLDERS)}"
        if self.get(file_id) is None:
            return f"File #{file_id} not found."
        self.db.execute("UPDATE files SET folder = ? WHERE id = ?", (folder, file_id))
        return f"#{file_id} moved to {folder}."

    def register_actions(self, approvals: ApprovalGate) -> None:
        def delete(p: dict) -> str:
            f = self.get(int(p["file_id"]))
            if f is None:
                return "Already gone."
            Path(f.path).unlink(missing_ok=True)
            self.db.execute("UPDATE files SET status = 'deleted' WHERE id = ?", (f.id,))
            self.db.execute("DELETE FROM files_fts WHERE file_id = ?", (f.id,))
            return f"File #{f.id} {f.name} deleted."
        approvals.register(ActionSpec("files.delete", Risk.IRREVERSIBLE, "Permanently delete a stored file.", delete))

    async def request_delete(self, file_id: int) -> str:
        f = self.get(file_id)
        if f is None:
            return f"File #{file_id} not found."
        await self.ctx.request_approval("files.delete", {"file_id": f.id},
                                        summary=f"Permanently delete file #{f.id} {f.name} from the server.",
                                        requested_by="files")
        return "Waiting for your approval."
