# Backlog

Build order: core → workers → system health → plug-ins. Nothing below is built
until approved. Each plug-in is added only after approval, read-only first.

## Phase 1: Core and boss (built)

- [x] Telegram boss/orchestrator
- [x] Task queue
- [x] Model router with per-task cost logging
- [x] Memory with full-text search
- [x] Approval gate
- [x] Budget gate ($100/month, warnings at 70% and 90%)
- [x] Plug-in layer (off until approved, read before write)

## Phase 2: Worker agents and the attribution rule

- [x] Groundwork: worker routing, scheduler for timed jobs, model override (`use opus`, `/tier`), per-role tiers, per-agent caps

- [x] Fiverr agent, draft-only (offers, gig/profile text, buyer replies) with on-platform rule checks. Never sends.
- [x] Project team: a small professional developer team (tech lead, developer, reviewer/QA, docs), one project at a time, draft PRs only
- [x] Research team for any topic: lead + parallel readers, web and paper search plug-ins, cited reports, novelty checks newest to oldest (TransformX is one use)
- [x] Schedule manager (daily plan, deadlines, reminders, morning briefing; Google Calendar behind a plug-in, local fallback first)
- [x] GitHub manager (issues as tasks, branches, draft PRs only, CI status, portfolio updates). GitHub backup comes with Phase 3 auto-backup.
- [x] No visible AI contributor across all managed repos (settings, commit identity, outgoing-text scan, hooks installer, /gh_audit)

## Phase 3: System health

- [x] Uptime monitor (systemd watchdog and auto-restart, 5-minute health check, Telegram alerts, optional dead-man's switch)
- [x] Auto-backup (nightly; 7 daily + 4 weekly; restore test every 28 days; secrets excluded; optional private GitHub copy)
- [x] Weekly cost digest (spend per agent and model vs cap, forecast, costliest tasks, backup status)
- [ ] Google Drive as a second off-server backup target (plug-in, after approval)
- [ ] Encrypted backups (passphrase from the environment)

## Phase 4: Plug-ins (each only after approval)

- [x] Email triage: read-only Gmail, three daily checks, job links, reply drafts
- [x] Research scout: daily new papers on any watch topics (TransformX is one), ranked by the cheap model
- [x] Files and notes: documents sent to the bot, summarised, full-text search (Google Drive later)
- [x] Portfolio updater: profile README as a draft PR
- [x] Job/internship tracker: pipeline, fit checks against a career profile, deadline reminders, follow-up nudges, twice-weekly job watch
- [x] Application helper: tailored CVs, cover letters and answers from the master CV, with an honesty check (drafts only)
- [ ] PDF or DOCX export of application documents
- [x] Code reviewer: PR reviews to Telegram, optional approved comment, daily auto-review
- [x] Docs writer: README and docs as a draft PR
- [ ] Calorie tracking by photo (not chosen)
- [x] Study/internship prep: prep packs, practice interviews, study plans in the calendar
- [x] Reminders (schedule manager)
- [ ] News/paper digest (one morning message)
- [ ] Voice notes to tasks
- [x] Idea capture (/note and memory)
- [x] Knowledge search (/search over notes, task results, file summaries; /file_search)
- [ ] External tools (Gmail, Drive/Docs, Notion) as plug-ins

## Suggested, not chosen

- Earnings tracker
- Client follow-up reminders
- Secret scanner beyond the pre-push scan
- Dependency updater

## Later / optional

- Voice boss
- Agent debate
- Self-improvement loop
- Multi-language replies
- [x] Web dashboard: JARVIS-style HUD, live agent network, comms, approvals, spend charts, all sections; Telegram-code login
