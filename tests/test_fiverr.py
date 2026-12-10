"""Fiverr agent: draft-only, rule checks, copy-ready delivery."""

from types import SimpleNamespace as NS

import pytest

from jarvis.boss.telegram_bot import TelegramNotifier, _rest, build_application
from jarvis.fiverr.drafts import check_draft
from tests.fakes import text_response, tool_response, triage_json

CLEAN = ("Hi Sam, thanks for the clear brief. I can build the Python scraper with "
         "retry logic and CSV export in 3 days, including tests. Could you share 2-3 sample pages?")


@pytest.mark.parametrize("body, reason", [
    ("Email me at sam.dev@gmail.com for details", "email"),
    ("Call +82 10 1234 5678 anytime", "phone"),
    ("Let's continue on WhatsApp", "outside Fiverr"),
    ("I accept PayPal too", "outside Fiverr"),
    ("See my work at https://myportfolio.dev", "outside link"),
    ("We can do it off Fiverr for less", "outside Fiverr"),
])
def test_blocking_rules(settings, body, reason):
    check = check_draft("reply", "Reply", body, settings.fiverr)
    assert not check.ok and any(reason in b for b in check.blocking)


@pytest.mark.parametrize("body", [
    CLEAN,
    "Delivery by 2026-12-20, budget $150, 1200 words max.",
    "My gig: https://www.fiverr.com/jubayer/python-scraper",
])
def test_clean_text_passes(settings, body):
    assert check_draft("offer", "Offer", body, settings.fiverr).ok


def test_warnings(settings):
    check = check_draft("reply", "Reply", "Please leave a 5-star review when done!", settings.fiverr)
    assert check.ok and "reviews" in check.warnings[0]
    gig = check_draft("gig", "I will " + "build " * 20, "x" * 1300, settings.fiverr)
    assert gig.ok and len(gig.warnings) == 2
    assert "profile text" in check_draft("profile", "Bio", "y" * 700, settings.fiverr).warnings[0]


async def test_worker_drafts_and_never_sends(services, backend, notifier):
    services.drafts.set_profile("Python developer. Scrapers, automation, APIs. $50-300. Friendly, concise.")
    services.queue.create("Reply to Sam", "Buyer Sam asks for a scraper with CSV export.", owner_agent="fiverr",
                          tier="standard")
    backend.work += [
        tool_response("fiverr_profile", {}, model="claude-sonnet-5-5"),
        tool_response("fiverr_save_draft", {"kind": "reply", "title": "Scraper reply", "recipient": "Sam",
                                            "body": CLEAN + " Or email me at a@b.co"}, model="claude-sonnet-5-5"),
        tool_response("fiverr_save_draft", {"kind": "reply", "title": "Scraper reply", "recipient": "Sam",
                                            "body": CLEAN}, model="claude-sonnet-5-5"),
        text_response("Drafted a reply to Sam. Suggest $120, 3 days.", model="claude-sonnet-5-5"),
    ]
    await services.pool.run_once()

    first_call = backend.calls[0]
    tool_names = {t["name"] for t in first_call["tools"]}
    assert {"fiverr_profile", "fiverr_save_draft"} <= tool_names
    assert not {n for n in tool_names if any(w in n for w in ("send", "post", "submit", "publish"))}
    assert "can never send" in first_call["system"]
    # The conversation list is shared between calls; read it by position at the end.
    convo = backend.calls[-1]["messages"]
    assert "Python developer" in convo[2]["content"][0]["content"]
    refused = convo[4]["content"][0]
    assert refused["is_error"] and "email address" in refused["content"]

    drafts = services.drafts.recent()
    assert len(drafts) == 1 and drafts[0].body == CLEAN and drafts[0].status == "draft"
    header, body = notifier.texts[-3], notifier.texts[-2]
    assert header.startswith("✉️ Fiverr draft #1 (reply): Scraper reply · for Sam")
    assert "send it yourself" in header and body == CLEAN
    assert notifier.texts[-1].startswith("✅ #1 Reply to Sam") and "Suggest $120" in notifier.texts[-1]


async def test_missing_profile_is_reported_to_model(services, backend):
    services.queue.create("Gig", "Write my gig", owner_agent="fiverr")
    backend.work += [tool_response("fiverr_profile", {}), text_response("Need your profile first.")]
    await services.pool.run_once()
    assert "/fiverr_profile" in backend.calls[1]["messages"][-1]["content"][0]["content"]


async def test_triage_routes_to_fiverr(services, backend):
    backend.triage.append(text_response(triage_json(agent="fiverr", kind="writing", title="Reply to buyer")))
    await services.boss.handle_message("draft a reply to this buyer: can you build a scraper?")
    task = services.queue.get(1)
    assert task.owner_agent == "fiverr" and task.tier == "standard"


async def test_commands(services, notifier):
    fv = services.boss.fiverr
    assert "No profile yet" in fv.profile()
    assert fv.profile("Python dev.\nScrapers and APIs.").startswith("Saved")
    assert fv.profile() == "Python dev.\nScrapers and APIs."
    assert "No drafts yet" in fv.list()
    services.drafts.add("offer", "Logo brief", "Hello there", recipient="Ana")
    assert fv.list().startswith("#1 [offer · draft] Logo brief · Ana")
    out = await fv.show(1)
    assert notifier.texts[-1] == "Hello there" and "send it yourself" in out
    assert fv.mark(1, "sent") == "Draft #1 marked sent."
    assert "not found" in await fv.show(99)
    with pytest.raises(ValueError):
        fv.mark(99, "sent")


def test_raw_text_keeps_line_breaks():
    ctx = NS(chat_data={"_raw_text": "/fiverr_profile Python dev.\nScrapers."})
    assert _rest(ctx) == "Python dev.\nScrapers."
    assert _rest(NS(chat_data={"_raw_text": "/fiverr_profile"})) == ""


def test_fiverr_commands_registered(services):
    app = build_application("123456789:" + "A" * 35, 42, services.boss, TelegramNotifier(42))
    commands = {c for g in app.handlers.values() for h in g for c in getattr(h, "commands", ())}
    assert {"fiverr_profile", "drafts", "draft", "draft_sent", "draft_discard"} <= commands
