"""Nightly backup: contents, rotation, restore test, private GitHub copy."""

import zipfile
from datetime import timedelta

import pytest

from jarvis.core.kv import KV
from jarvis.github.plugin import GitHubService
from jarvis.health.backup import BackupManager
from tests.github_fake import FakeGitHub


def manager(services, clock, *, repo="", fake=None, approve_write=True):
    settings = services.settings
    settings.backup.github_repo = repo
    github = GitHubService(settings.github, "t", fake.transport if fake else None)
    if approve_write:
        services.plugins.approve("github", "read")
        services.plugins.approve("github", "write")
    return BackupManager(settings, services.db, KV(services.db, clock), github, services.plugins, clock)


async def test_backup_contents_and_restore_test(services, clock):
    services.queue.create("Keep me", "x")
    services.memory.add("decision", "Venue", "EMNLP")
    bm = manager(services, clock)
    result = await bm.run()
    assert result.daily.name == "jarvis-2026-12-11.zip" and result.uploaded is None
    with zipfile.ZipFile(result.daily) as zf:
        assert sorted(zf.namelist()) == ["config.toml", "jarvis.db", "manifest.json"]
        assert b"not included" in zf.read("manifest.json")
    ok, msg = bm.restore_test()
    assert ok and "1 tasks, 1 notes" in msg
    assert not bm.restore_test_due()
    clock.advance(days=29)
    assert bm.restore_test_due()
    assert "Daily: 2026-12-11" in bm.list() and "Restore test: 2026-12-11 passed" in bm.list()


async def test_rotation_keeps_7_daily_and_4_weekly(services, clock):
    bm = manager(services, clock)
    for _ in range(45):
        await bm.run()
        clock.advance(days=1)
    assert len(list((bm.root / "daily").glob("*.zip"))) == 7
    assert len(list((bm.root / "weekly").glob("*.zip"))) == 4


async def test_corrupt_backup_fails_restore_test(services, clock):
    bm = manager(services, clock)
    result = await bm.run()
    result.daily.write_bytes(b"not a zip")
    ok, msg = bm.restore_test()
    assert not ok and msg.startswith("❌")


async def test_copy_to_private_github_repo(services, clock):
    fake = FakeGitHub(repo="jarvis-backups", private=True)
    bm = manager(services, clock, repo="jarvis-backups", fake=fake)
    first = await bm.run()
    assert first.uploaded and first.upload_error is None
    tree = next(b for m, p, b in fake.requests if m == "POST" and p.endswith("/git/trees"))
    assert sorted(e["path"] for e in tree["tree"]) == ["daily/fri.zip", "latest.zip", "weekly/week-2.zip"]
    refs = [(m, b) for m, p, b in fake.requests if p.endswith("/git/refs")]
    assert refs[0][1]["ref"] == "refs/heads/backups"
    clock.advance(days=1)
    await bm.run()
    patch = [b for m, p, b in fake.requests if m == "PATCH"]
    assert patch and patch[0]["force"] is False
    commit = [b for m, p, b in fake.requests if m == "POST" and p.endswith("/git/commits")][-1]
    assert commit["author"]["name"] == "Jubayer" and commit["message"] == "Backup 2026-12-12 18:00"


async def test_public_repo_refused(services, clock):
    fake = FakeGitHub(repo="jarvis-backups", private=False)
    result = await manager(services, clock, repo="jarvis-backups", fake=fake).run()
    assert result.uploaded is None and "not private" in result.upload_error
    assert [m for m, *_ in fake.requests if m != "GET"] == []
    assert result.daily.exists()                      # the local backup still happened


async def test_upload_needs_write_approval(services, clock):
    fake = FakeGitHub(repo="jarvis-backups", private=True)
    result = await manager(services, clock, repo="jarvis-backups", fake=fake, approve_write=False).run()
    assert "not approved" in result.upload_error and fake.requests == []
