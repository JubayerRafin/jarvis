# J.A.R.V.I.S.

[![tests](https://github.com/JubayerRafin/jarvis/actions/workflows/tests.yml/badge.svg)](https://github.com/JubayerRafin/jarvis/actions/workflows/tests.yml)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3ee8ff)
![SQLite](https://img.shields.io/badge/storage-SQLite-3ee8ff)
![Telegram and web](https://img.shields.io/badge/interface-Telegram%20%2B%20web-3ee8ff)
![MIT license](https://img.shields.io/badge/license-MIT-3ee8ff)

**A personal multi-agent assistant that runs my day-to-day work from Telegram and a live web dashboard.**

One boss agent reads what I ask, picks the cheapest AI model that can do the job
well, and hands the work to a team of specialist agents: calendar, research,
GitHub, a small developer team, job applications, Fiverr drafts and more. It asks
me before anything risky, and it keeps total AI spend under a hard monthly cap.
Agents work task by task and stop, so nothing burns money in the background.

![JARVIS dashboard: budget gauge, live agent network, tasks and approvals](docs/screenshots/home.png)

## Highlights

- **A team, not a chatbot.** A boss agent routes each request to one of nine
  specialist agents. The research team runs reader agents in parallel. The
  developer team has a tech lead, a developer, a reviewer and a docs writer
  that build a project milestone by milestone.
- **Cost control built in.** Each task gets the cheapest capable model
  (Haiku, Sonnet or Opus). Every call is priced and logged, and its
  worst-case cost is checked against a $100 monthly cap before it is sent.
  You get warnings at 70% and 90%, per-agent caps, and a weekly cost digest.
- **Human in the loop.** One approval gate covers everything outward-facing,
  irreversible or costly: nothing is sent, published, merged or deleted
  without an explicit "yes".
- **Safe by design.**
  - GitHub changes are draft pull requests only; the code has no merge,
    force-push or delete paths.
  - Gmail is read-only, and Fiverr and email replies are drafts I send myself.
  - Secrets live only in environment variables, and logs are redacted.
  - The dashboard listens only locally, uses Telegram-code login and a strict
    content security policy.
- **Honest output.** Tailored CVs are fact-checked against my real CV.
  Research novelty claims must be checked against recent papers first.
- **Runs itself.** A systemd watchdog restarts the bot if it hangs. A
  5-minute health check alerts me on Telegram. Nightly verified backups have
  automatic restore tests.
- **Tested.** 290+ tests run with a mocked model and mocked Telegram, GitHub,
  Gmail and paper-search APIs, in CI on every push.

## Screenshots

| Money: spend against the cap, by agent and model | Job and internship pipeline |
|---|---|
| ![Spend dashboard](docs/screenshots/money.png) | ![Job pipeline](docs/screenshots/jobs.png) |
| **Task detail with plain-language controls** | **Sign in with a one-time code on Telegram** |
| ![Task detail](docs/screenshots/task.png) | ![Login](docs/screenshots/login.png) |

<p align="center"><img src="docs/screenshots/mobile.png" alt="Phone layout" width="300"></p>

*Screenshots use the demo's sample data. Run `python scripts/dashboard_demo.py`
to explore it locally without any API keys.*

## What it does

| Area | What JARVIS does |
|---|---|
| **Boss** | Reads every message, answers or asks one clarifying question, routes work, reports results with their cost |
| **Calendar** | Local calendar, deadlines, reminders, a morning briefing, clash checks; moving or cancelling events asks first |
| **Research** | Web and paper search with parallel readers, cited reports, novelty checks for ideas, a daily new-paper scout |
| **GitHub** | Reads repos, issues and CI; proposes draft pull requests; reviews pull requests; writes docs and the portfolio README |
| **Dev team** | Plans a project into milestones and builds each one with code review, as draft pull requests |
| **Career** | Job and internship tracker with fit scores and deadline reminders; tailored CVs and cover letters; interview practice |
| **Fiverr** | Drafts offers and buyer replies within Fiverr's rules; never logs in or sends |
| **Inbox and files** | Read-only Gmail triage with reply drafts; documents sent to the bot become searchable notes |
| **System** | Budget gate, approval gate, memory with full-text search, plug-ins that stay off until approved, health checks, backups |

## Architecture

```
You ── Telegram / web ── Boss ─┬─ Task queue      (SQLite: status, owner, cost, result)
                               ├─ Model router    (cheap / standard / strong tiers)
                               ├─ Budget gate     (monthly cap, warnings, per-agent caps)
                               ├─ Approval gate   (outward / irreversible / spend)
                               ├─ Memory          (notes with full-text search)
                               ├─ Plug-in layer   (off until approved, read before write)
                               ├─ Scheduler       (reminders, briefing, backups, digests)
                               └─ Agents          general, calendar, github, research (+ readers),
                                                  dev team (lead, developer, reviewer, docs), fiverr,
                                                  jobs, applications, coach
```

**Stack:** Python 3.12 · asyncio · Anthropic API · python-telegram-bot ·
aiohttp · SQLite with FTS5 · plain HTML, CSS and JavaScript · systemd ·
GitHub Actions. It runs on a single small VPS.

**Design choices**
- **Task-based, not always-on.** Agents run when there is work, then stop. A
  typical month costs about $25–50 of the $100 cap.
- **One place for every model call.** A single client checks the budget,
  routes the model, prices the call and logs it. No agent can bypass it.
- **One approval gate.** Every risky action is registered with a risk level,
  and the gate runs it at most once, only after an explicit yes, and never
  after it expires.
- **Read-only first.** Every outside connection is a plug-in that is off
  until approved, read access before write access.

Status: Phases 1–4 are built: core, agents, system health and plug-ins. See
[BACKLOG.md](BACKLOG.md) for what could come next.

---

## 1. Run it locally

Requires Python 3.12+ and git.

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt        # Windows: .venv\Scripts\pip
git config core.hooksPath hooks                      # enable the attribution guard
.venv/bin/python -m pytest                           # all tests; no keys or network needed
cp .env.example .env                                 # then fill it in (never commit it)
.venv/bin/python -m jarvis check                     # validates config and secrets
.venv/bin/python -m jarvis                           # starts the bot
```

### Telegram setup (once)

1. In Telegram, message **@BotFather**, send `/newbot`, and copy the token into
   `TELEGRAM_BOT_TOKEN`.
2. Leave `TELEGRAM_ALLOWED_CHAT_ID` empty and start JARVIS. It runs in
   **setup mode**: send `/start` to your bot and it replies with your chat ID.
3. Put that number in `TELEGRAM_ALLOWED_CHAT_ID`, add `ANTHROPIC_API_KEY`
   (from console.anthropic.com), and restart. From now on the bot answers only
   your chat and ignores everyone else.

---

## 2. Deploy to a VPS (Hostinger KVM 1, Ubuntu 24.04)

The setup works on any Ubuntu 24.04 VPS. The bot uses outbound long polling, so the server needs **no open ports**
besides SSH. It keeps running when your laptop is off.

1. **Create the server.** In Hostinger hPanel, set up the KVM 1 VPS with the
   plain **Ubuntu 24.04** operating system (no control panel). Add your SSH
   key, and note the server IP shown in hPanel. Optional but recommended: in
   hPanel's VPS firewall settings, allow only SSH (port 22) inbound. KVM 1 is
   plenty: JARVIS calls the model API and runs no local models, so it needs
   well under 1 GB of RAM and a few GB of disk.
2. **Get the code onto it.**
   ```bash
   ssh root@YOUR_SERVER_IP
   git clone https://github.com/JubayerRafin/jarvis.git /opt/jarvis
   ```
3. **Install.**
   ```bash
   sudo bash /opt/jarvis/deploy/setup-ubuntu.sh
   ```
   This installs Python packages into `/opt/jarvis/.venv`, creates a locked-down
   `jarvis` service user, creates `/etc/jarvis/jarvis.env` (mode 600), installs
   and enables the systemd service, and turns on the firewall (SSH only).
4. **Add secrets and start.**
   ```bash
   sudo nano /etc/jarvis/jarvis.env      # TELEGRAM_BOT_TOKEN, ANTHROPIC_API_KEY
   sudo systemctl start jarvis           # setup mode: /start tells you your chat ID
   sudo nano /etc/jarvis/jarvis.env      # TELEGRAM_ALLOWED_CHAT_ID
   sudo bash /opt/jarvis/deploy/restart.sh
   ```
   You should get "Restarted" or task messages in Telegram, and `/help` works.

**Day-to-day commands on the server**

| What | Command |
|---|---|
| Restart (one command) | `sudo bash /opt/jarvis/deploy/restart.sh` |
| Update to latest code | `sudo bash /opt/jarvis/deploy/update.sh` |
| Live logs | `journalctl -u jarvis -f -o cat` |
| Spend this month | `sudo bash /opt/jarvis/deploy/jarvis-cli.sh spend` |
| Config and secrets check | `sudo bash /opt/jarvis/deploy/jarvis-cli.sh check` |
| Backup now | `/backup_now` in Telegram, or `sudo bash /opt/jarvis/deploy/backup-now.sh` |
| Health check now | `sudo systemctl start jarvis-health && journalctl -u jarvis-health -n 5 -o cat` |
| When the next check runs | `systemctl list-timers jarvis-health.timer` |

systemd starts the bot on boot and restarts it if it crashes or hangs (see
section 6). Tasks that were running during a restart are re-queued.

---

## Web dashboard

Everything you can do in Telegram, plus a live view of everything going on.
It is styled as a JARVIS heads-up display.

- **HUD:** a budget gauge, a live network of the boss and every agent that
  lights up while it works, running and queued operations, approvals with
  Authorize and Deny buttons, today's timeline with a "now" marker, upcoming
  scheduled jobs, the dev-team project, system vitals, and **Comms**. Comms
  shows every message JARVIS sends you, mirrored from Telegram, and you can
  type to the boss and reply to its questions there.
- **Pages:** Ops (tasks with details, cancel, retry, change model), Spend
  (30-day chart, by agent and model, costliest tasks), Time (calendar and
  reminders), Jobs (pipeline board), Drafts (with copy buttons), Memory
  search, Files, Plug-ins (approve or revoke), and Systems (health and the
  weekly digest).
- **Login without passwords:** press "Send code to my Telegram" and type the
  6-digit code JARVIS sends you. Codes last 10 minutes and allow 5 attempts,
  and at most 5 codes can be requested per hour. Sessions last 14 days
  (`[web] session_days`).
- **Security:** it listens only on the server itself (`127.0.0.1:8710`); the
  config refuses anything else. Cookies are HttpOnly and SameSite=Strict, and
  every action needs a header a cross-site page cannot send. A strict content
  security policy applies, the page loads nothing from other sites, and all
  text, including email subjects and buyer messages, is shown as plain text.

**Open it from your laptop** with an SSH tunnel (nothing to install):
```bash
ssh -L 8710:127.0.0.1:8710 root@YOUR_SERVER_IP
```
then browse to http://localhost:8710 while that SSH session is open.

**Optional, on your own domain with HTTPS:** see `deploy/Caddyfile.example`
(Caddy gets the certificate automatically), then put `[web] public = true` in
`/opt/jarvis/config.local.toml`. That file holds server-only settings, overrides
`config.toml`, and is never committed, so `git pull` updates stay clean.

**Preview the design locally** without keys, using sample data:
`python scripts/dashboard_demo.py`, then open
http://127.0.0.1:8711/demo-login.

The dashboard runs inside the bot's own process, so it adds only a few tens
of MB of memory; a Hostinger KVM 1 is plenty.

---

## 3. Using the boss

Send a task in plain words, for example *"Draft a 150-word abstract for the
TransformX paper, deadline Friday"*. The boss replies with the task number, the
model tier and an estimated cost, and later with the result and its actual cost:

```
✅ #12 Draft TransformX abstract
sonnet-5-5 · 4.1K in / 900 out · $0.02 · month $3.40/$100.00
<result>
```

If something essential is missing, you get a ❓ question. **Reply to that
message** to answer it.

**Choosing the model.** The boss picks the model automatically and shows it,
with the estimated cost, before any work starts. To choose yourself, start
the message with `use opus`, `use sonnet` or `use haiku`, for example
`use opus: check the novelty of my redaction idea`. To change a task that has
not started yet, send `/tier 12 opus`. The budget gate still applies: a forced
Opus task above the ask limit still waits for your approval.

| Command | What it does |
|---|---|
| `/tasks`, `/status <id>` | Open tasks; one task's detail, cost and history |
| `/cancel <id>`, `/retry <id>` | Cancel a task; re-queue a failed or blocked one |
| `/tier <id> <model>` | Change a task's model before it runs: opus, sonnet, haiku (or strong, standard, cheap) |
| `/delete_task <id>` | Delete a task (asks for approval) |
| `/note [kind] <text>` | Save a note; kinds: project, decision, preference, fact |
| `/search <words>` | Search notes and past task results |
| `/forget <id>` | Delete a note (asks for approval) |
| `/approvals`, `/approve <id>`, `/reject <id>` | Pending approvals (buttons also work) |
| `/spend` | Spend this month by agent and model, with a forecast |
| `/plugins`, `/plugin_approve <name> read\|write`, `/plugin_revoke <name>` | Plug-in access |

### Schedule manager

Times are Korea time (`[app] timezone` in `config.toml`). Write a time as
`YYYY-MM-DD HH:MM`, a date as `YYYY-MM-DD`, or just `HH:MM` for the next time
that clock time comes round.

- **In plain words:** "add my exam on Dec 20 at 10", "what do I have next
  week?", "remind me tomorrow at 7 to call home". The boss routes these to the
  schedule worker on the cheapest model (about $0.002 each).
- **Morning briefing:** every day at 08:00 you get today's events, overlaps,
  deadlines for the next 7 days (calendar deadlines and task deadlines), what
  is waiting on you, and this month's spend, plus a short suggested plan from
  the cheap model. Change the time with `/briefing 07:30`.
- **Reminders:** events get a reminder 30 minutes before by default
  (`[schedule] event_reminder_minutes`). Reminders survive restarts; one that
  was due while the bot was offline is still sent, marked late.
- **Approval rule:** adding events and reminders is direct. Moving or
  cancelling an event always asks you first. The local calendar cannot invite
  people.
- **Google Calendar** is not connected. Its interface is in
  `jarvis/schedule/google.py`; it becomes a plug-in only after you approve it,
  read-only first. Until then everything uses the local calendar.

These commands never call a model, so they cost nothing:

| Command | What it does |
|---|---|
| `/today` | Today's briefing without the model's suggested plan |
| `/agenda [days]` | Events and deadlines for the next days (default 7) |
| `/event <when> [category] <title>` | Add an event, e.g. `/event 2026-12-20 10:00 study Exam` |
| `/deadline <date> [category] <title>` | Add a deadline, e.g. `/deadline 2026-12-24 paper Submit draft` |
| `/remind <when> <text>` | One-off reminder, e.g. `/remind 19:30 call home` |
| `/reminders`, `/unremind <id>` | List or cancel reminders |
| `/briefing [HH:MM\|off\|now]` | Show, change, turn off, or send the briefing now |
| `/move_event <id> <when>`, `/cancel_event <id>` | Move or cancel an event (asks for approval) |

Categories: project, paper, fiverr, internship, study, personal, other.

### GitHub manager

The github worker reads your repositories and proposes changes. It can open a
**draft** pull request from a new branch, create an issue, or comment, and
each of those waits for your Approve button. It has no way to merge,
force-push, delete branches or repositories, or write to `main`, `master` or
a repository's default branch.

**Set up access (read-only first):**

1. On GitHub: Settings → Developer settings → Personal access tokens →
   Fine-grained tokens → Generate new token. Resource owner: your account.
   Repository access: *only select repositories*. Permissions, all **Read**:
   Metadata, Contents, Issues, Pull requests, Actions, Commit statuses.
2. Put it in `GITHUB_TOKEN` (`.env` locally, `/etc/jarvis/jarvis.env` on the
   server) and restart.
3. In Telegram: `/plugin_approve github read`.

**Later, to let it propose changes:** edit the token so Contents, Issues and
Pull requests are **Read and write** (and **Workflows** too, if JARVIS should
add GitHub Actions files), then send `/plugin_approve github write`.
Every single proposal still shows what will happen (repo, new branch, files,
commit message, author) and waits for Approve. Draft pull requests work on
public repositories; private ones need a paid GitHub plan.

**Ask in plain words**, for example "update my profile README with the JARVIS
project" or "fix issue 3 in jarvis". Code work runs on the strong model
(about $0.40); for small doc changes start with `use sonnet` (about $0.05).

**No AI credit, enforced in three places:**

- Every commit JARVIS makes uses `[github] author_name` and `author_email`
  from `config.toml`, and every outgoing text (commit message, file contents,
  pull request, issue, comment) is scanned before it is sent. Anything that
  credits an AI assistant is refused.
- `/gh_audit <repo>` checks a repository's recent commits and pull requests.
- Your local clones: `python scripts/install_hooks.py <path-to-repo>` adds the
  same commit-msg and pre-push checks to any other repository.

These commands are read-only and never call a model (no cost):

| Command | What it does |
|---|---|
| `/gh_repos` | Your repositories |
| `/gh_issues <repo>` | Open issues |
| `/gh_take <repo> <issue>` | Turn an issue into a task for the github worker |
| `/gh_ci <repo> [branch]` | CI status of a branch (default branch if empty) |
| `/gh_audit <repo>` | Check recent commits and pull requests for AI attribution |

A repo can be written as `jarvis` (your account, from `[github] owner`) or
`owner/name`.

**Code reviewer, docs writer and portfolio updater (plug-ins)**

- `/review_pr <repo> <number>` (`/plugin_approve code_review read`): a
  review on Sonnet for bugs, security problems and missing tests, sent to you
  with issues by severity. If GitHub write access is approved, you also get
  an Approve button to post it on the pull request as a comment, written as
  you. `[code_review] auto_repos` reviews open pull requests in those repos
  daily, whenever they have new commits. About $0.03-0.10 per review.
- `/docs_write <repo> [focus]` (`/plugin_approve docs_writer read`): the
  github worker reads the repo and proposes a README and docs as a draft
  pull request, documenting only what exists.
- `/portfolio_update [notes]` (`/plugin_approve portfolio read`): updates the
  Projects section of your profile README (`[portfolio] repo`, by default
  JubayerRafin/JubayerRafin) as a draft pull request, including projects the
  developer team finished.

### Research team

Ask about any topic in plain words: "research the best open-source OCR
engines", "what changed in EU AI rules this year?", "is my idea of X new?".

- **How it works:** a research lead (Sonnet) handles small questions itself.
  For broad ones it splits the question into up to 3 sub-questions and runs
  **reader agents in parallel** (Haiku), each searching and returning cited
  findings. The lead then writes one short report: the answer first, key
  findings with [n] citations, and a numbered source list with dates.
- **Novelty checks:** for "is this idea new?", it searches papers newest
  first, lists the closest prior work with dates and links, and only says
  "Prior work exists" or "No close prior work found in the N papers checked
  (this is not proof of novelty)". It never calls an idea new without the
  check, and it suggests 2-3 buildable contributions, not reworded features.
- **Sources are plug-ins you approve:**
  - `/plugin_approve web read`: web search and page reading through the
    model API. Each search costs $0.01 and counts toward the budget (up to 5
    searches per model call).
  - `/plugin_approve papers read`: arXiv and Semantic Scholar, free and
    read-only. Only the search words are sent.
  Without either, the lead answers from its own knowledge, marked as not
  checked against sources, and refuses to give a novelty verdict.
- **Settings:** `[research]` sets how many readers run and how many rounds
  each gets. `[agents.research] roles.reader` sets the readers' model.
  Say `use opus: ...` for deep work.
- `/papers <keywords>`: a quick paper list, newest first, with no model and
  no cost.

### Research scout (plug-in)

A daily check for **new** papers on topics you watch, for example your
paper's area, a technique you use, or a competitor's work.

1. `/plugin_approve papers read` and `/plugin_approve scout read`. The scout
   is off until both are approved.
2. `/scout_add layout-preserving document translation` (up to 10 topics).
3. Every day at 07:30 (`[scout] time`) it searches arXiv and Semantic
   Scholar, keeps papers from the last 7 days that it has not shown you
   before, and asks the cheap model once per topic to keep only the relevant
   ones with one line on why each matters. You get one message, and only when
   something is new. Results are also saved to memory, so `/search` finds
   them later.

| Command | What it does |
|---|---|
| `/scout_add <topic>` | Watch a topic |
| `/scout` | Watched topics and how many papers were checked |
| `/scout_remove <id>` | Stop watching (the history is kept) |
| `/scout_now` | Run the check now |

Cost: paper search is free, and ranking is about $0.002 per topic on days with
new papers. Set `[scout] use_model = false` to get a plain list by date for
free.

### Job and internship tracker (plug-in)

Tracks your applications, checks fit, and reminds you before deadlines. It
**never applies, sends or submits anything** for you.

1. `/plugin_approve jobs read`, then save your career profile once:
   `/career_profile` followed by your skills, study, experience, goals,
   location and visa constraints (several lines are fine). Fit checks use
   only this profile.
2. Paste a posting and say "track this", or send `/job_add <text or link>`.
   The jobs worker extracts company, role, location and deadline, rates the
   fit from 1 to 5 with the strongest match and the biggest gap, and saves it.
   Links are opened only if web search is approved; otherwise it asks you to
   paste the text.
3. **Deadlines:** for jobs you are interested in or applying to, the deadline
   goes into your calendar (so the morning briefing shows it) with reminders
   3 days and 1 day before at 09:00 (`[jobs] remind_days`). Moving a job to
   applied or later stops its reminders.
4. **Pipeline:** suggested → interested → applying → applied → interview →
   offer, or rejected, withdrawn or archived. Tell it in plain words ("I
   applied to Naver") or use `/job_status <id> <status> [note]`. `/jobs`
   nudges you to follow up on applications with no update for 14 days.
5. **Job watch (optional):** `/job_watch_add summer 2027 ML internship Seoul`.
   On Mondays and Thursdays at 09:30 (`[jobs] watch_days`, `watch_time`) it
   searches the web for each saved search, keeps real postings with a fit of
   3 or more (`min_fit`), and saves new ones as "suggested" for you to review.
   You get a message only when something new turns up. It needs
   `/plugin_approve web read`.

| Command | What it does |
|---|---|
| `/job_add <text or link>` | Track a posting |
| `/jobs`, `/job <id>` | Pipeline with deadlines and follow-ups; one job in detail |
| `/job_status <id> <status> [note]` | Move a job along the pipeline |
| `/career_profile [text]` | Show or save your career profile |
| `/job_watch_add <search>`, `/job_watch`, `/job_watch_remove <id>`, `/job_watch_now` | Saved searches for the job watch |

### Application helper (plug-in)

Tailored CVs, cover letters and answers to application questions, written
**only from your own master CV**, as drafts you review and send yourself.

1. `/plugin_approve applications read`, then save your full CV once:
   `/cv` followed by the text (education, experience, projects, skills,
   awards). Your career profile from the job tracker is used too.
2. `/apply <job id>` for a tailored CV and a cover letter for a tracked job,
   or `/apply <job id> cover|cv|answer [notes or the questions]`, or ask in
   plain words ("write a cover letter for job 4, mention my TransformX demo").
3. **Honesty check:** before you see anything, a cheap model compares the
   draft with your master CV and profile and lists any claim they do not
   support: a skill, tool, degree, employer, date, number or achievement. Such
   a draft is refused and rewritten. Drafts that mention AI are refused too.
4. Each document arrives as its own message to copy. The tracked job moves
   to "applying" and gets a note pointing to the draft; its deadline
   reminders continue until you mark it applied.

| Command | What it does |
|---|---|
| `/cv [text]` | Show or save your master CV |
| `/apply <job id> [cv\|cover\|both\|answer] [notes]` | Draft documents for a tracked job |
| `/app_docs [job id]` | Application documents, optionally for one job |
| `/draft <id>` | Send a document again as its own message |

Cost: about $0.05-0.10 per job for a CV and a cover letter (Sonnet), plus
about $0.002 per honesty check (Haiku).

### Study and internship prep (plug-in)

`/plugin_approve prep read`. The coach uses your master CV, career profile and
tracked jobs, and never invents experience.

- `/prep <job id> [notes]`: an interview prep pack with likely technical and
  behavioural questions, answer outlines from your real experience, topics to
  revise, and questions to ask them. It is saved as a note, so `/search`
  finds it.
- `/practice <job id or topic> [n]`: a practice interview, one question at a
  time. Answer by replying to the question; you get feedback, then the next
  question, and a short summary at the end.
- `/study_plan <goal, deadline, hours per week>`: a plan whose sessions go
  straight into your calendar, avoiding clashes. They show in the morning
  briefing and get the usual reminders.

### Files and notes (plug-in)

`/plugin_approve files read`, then send any document to the bot (up to 20 MB):
PDF, Word, PowerPoint, text, Markdown, code or CSV. It is stored on the server,
its text is indexed, and the cheap model writes a short summary with a folder
(project, paper, fiverr, internship, study, personal, other) and tags. Add a
caption to give it context. The summary also goes to memory, so `/search`
and the agents find it. Files without text, such as images or scans, are
stored but not searchable. About $0.002 per file.

| Command | What it does |
|---|---|
| `/files [folder]` | List files |
| `/file <id>` | Summary and details |
| `/file_search <words>` | Full-text search with snippets |
| `/file_move <id> <folder>` | Change the folder |
| `/file_delete <id>` | Delete (asks for approval) |

Files live in `data/files/` on the server. The nightly backup zip covers the
database, not these files; copy `data/files/` yourself if you need them
off-server.

### Email triage (plug-in, read-only Gmail)

JARVIS reads Gmail with the read-only permission and has no code that sends,
moves, labels or deletes mail.

**Connect once, on your laptop:**
1. In Google Cloud Console create a project, enable the **Gmail API**, set up
   the OAuth consent screen (External, add yourself as a test user), and
   create an OAuth client of type **Desktop app**. Download its JSON.
2. `python scripts/gmail_auth.py path/to/client_secret.json`. Your browser
   opens and you sign in. The script writes `GMAIL_CLIENT_ID`,
   `GMAIL_CLIENT_SECRET` and `GMAIL_REFRESH_TOKEN` into `.env` without
   printing them.
3. Copy those three lines to `/etc/jarvis/jarvis.env` on the server,
   restart, and send `/plugin_approve email read`.

At 08:00, 13:00 and 19:00 (`[email] check_times`) it sorts new mail matching
`[email] query`. It skips promotions and social by default, and Haiku sorts
everything in one cheap batch (about $0.001 per check). You get one message
only when something needs you: emails waiting for a reply, job emails (linked
to tracked jobs, with any interview date), Fiverr, deadlines, bills and
personal mail. Newsletters and alerts are skipped silently.

**Privacy:** only the sender, subject and Gmail's short preview are sent to
the model, unless you set `include_body = true`. The full text of one email
is read only when you ask for a reply draft.

| Command | What it does |
|---|---|
| `/inbox` | Emails still waiting for you |
| `/email_reply <id> [what to say]` | Reply draft to copy and send from Gmail (Sonnet, about $0.01-0.03) |
| `/email_done <id>` | Clear an email from the list |
| `/email_check` | Check now |

### Developer team

A small professional team builds one project at a time, milestone by
milestone. Every change reaches GitHub only as a **draft pull request you
approve**. You merge on GitHub yourself.

| Role | Default model | Job |
|---|---|---|
| Tech lead | Opus | Reads the repo, writes a short spec and 3-6 milestones |
| Developer | Opus | Builds one milestone: code, tests, and CI on the first one |
| Reviewer and QA | Sonnet | Checks each change for bugs, security, tests and AI mentions; sends it back once if needed |
| Docs writer | Haiku | Writes the README and usage docs in the last milestone |

**How a project runs:**

1. Create an empty repository on GitHub (JARVIS never creates or deletes
   repositories), with GitHub read and write access approved.
2. `/project_new <repo> <what to build>`. Several lines are fine. The tech
   lead plans it, and you get the spec and milestones with cost estimates to
   approve.
3. Each milestone asks before it starts, showing its model and estimate.
4. The developer builds it, the reviewer checks it (and can send it back),
   and then you approve the draft pull request: repo, new branch, files,
   commit message, review result and author.
5. If you have not merged the previous pull request yet, the next one builds
   on its branch (a stacked draft PR). Once you merge, it builds on `main`.

Tests run in GitHub Actions on the repository, never on your server.
Rejecting a pull request lets you say what to change with
`/milestone_redo <notes>`, or `/milestone_skip`. The team has its own monthly
cap (`[agents.devteam] monthly_cap_usd = 30`), and each role's model is set in
`[agents.devteam] roles`.

| Command | What it does |
|---|---|
| `/project_new <repo> <idea>` | Start a project (one at a time) |
| `/project` | Milestones, pull requests and CI status |
| `/project_pause`, `/project_resume`, `/project_cancel` | Control the project |
| `/milestone_redo <notes>`, `/milestone_skip` | After you reject a milestone's pull request |

### Fiverr agent (drafts only)

JARVIS **never logs in to Fiverr and never sends, posts or submits anything
there.** Fiverr has no public API for sellers and prohibits unauthorised
automation, so the agent only writes drafts that you copy and send yourself.

1. Save what the agent may say about you, once:
   `/fiverr_profile` followed by your skills, services, prices, delivery
   times and tone (several lines are fine). It never invents experience,
   clients or reviews beyond this profile and your notes.
2. Paste a buyer message or request and ask, for example "draft a reply to
   this buyer: ..." or "write an offer for this request: ...". Gig text and
   profile bios work the same way.
3. You get the draft as **its own message**, ready to copy, plus a short note
   with a suggested price or delivery time. Send it yourself on Fiverr, then
   `/draft_sent <id>` to keep track.

Every draft is checked before you see it. Drafts with an email address,
phone number, outside link, or contact or payment outside Fiverr are refused
and rewritten. Mentions of reviews or star ratings, and text over Fiverr's
length limits (`[fiverr]` in `config.toml`), come with a warning.

| Command | What it does |
|---|---|
| `/fiverr_profile [text]` | Show or save your seller profile |
| `/drafts` | Recent drafts with their status |
| `/draft <id>` | Send a draft again as its own message, to copy |
| `/draft_sent <id>`, `/draft_discard <id>` | Your own bookkeeping |

A draft costs about $0.03-0.06 (Sonnet). The commands are free.

---

## 4. Costs and the budget

- **Model tiers** live in `config.toml` (`[models.*]`): `triage` and `cheap`
  use Haiku, `standard` uses Sonnet, `strong` uses Opus. The boss labels each
  task with a *kind* and `[router.kind_to_tier]` maps kinds to tiers. Change
  models or prices in the config; no code edits are needed.
- **Model aliases** (`[router.aliases]`) map the words you can use in
  "use opus: ..." to tiers.
- **Per-agent settings** (`[agents.<name>]`, optional):
  `monthly_cap_usd` stops one agent at its own cap even when the overall cap
  has room, and `roles` sets the tier for each role inside a multi-role worker,
  for example planner on Sonnet and builder on Opus. `/spend` shows each
  capped agent as spent/cap.
- **Every model call is logged** with model, tokens and cost (table
  `llm_calls`), and added to its task.
- **Budget gate** (`[budget]`):
  - Warns in Telegram once at 70% and once at 90% of `monthly_cap_usd`.
  - Asks before any task estimated above `ask_above_usd` ($0.50 by default).
  - Stops non-essential work in the last `essential_reserve_usd` of the cap,
    and stops everything at the cap, checking each call's worst case before
    it is sent.
- **Check spend**: `/spend` in Telegram, or `jarvis-cli.sh spend` on the
  server. For a monthly report straight from the database:
  ```bash
  sudo -u jarvis sqlite3 /opt/jarvis/data/jarvis.db \
    "SELECT month, agent, model, ROUND(SUM(cost_usd),4) FROM llm_calls GROUP BY 1,2,3;"
  ```
- **Backstop**: also set a monthly spend limit of $100 in the Anthropic Console
  (Settings → Limits), so the cap holds even if something goes wrong here.

Typical prices (see `config.toml` for the exact rates):

| Task | Tier | Typical cost |
|---|---|---|
| Boss reading a message | triage (Haiku) | under $0.001 |
| Morning briefing with suggested plan | cheap (Haiku) | about $0.002 |
| Schedule request in plain words | cheap (Haiku) | about $0.002 |
| GitHub doc change, e.g. a README edit | standard (Sonnet, with `use sonnet`) | about $0.05 |
| GitHub issue or code change as a draft PR | strong (Opus) | about $0.40 |
| Research report: Sonnet lead, 3 Haiku readers, about 9 web searches | standard + cheap | about $0.15-0.25 |
| Fiverr draft (offer, reply, gig or profile text) | standard (Sonnet) | about $0.03-0.06 |
| Research scout, per topic on a day with new papers | cheap (Haiku) | about $0.002 |
| Tracking a pasted job posting | cheap (Haiku) | about $0.002 |
| Job watch, per saved search per run (3 web searches) | cheap (Haiku) | about $0.04 |
| Tailored CV and cover letter for one job, with honesty checks | standard + cheap | about $0.05-0.10 |
| Dev team: project plan | strong (Opus) | about $0.60 |
| Dev team: one milestone with review | Opus + Sonnet | about $0.75 |
| Dev team: small project of 4-6 milestones | mixed | about $4-6 (worst case about $15) |
| Routine task | cheap (Haiku) | about $0.002 |
| Drafting or analysis | standard (Sonnet) | about $0.06 |
| Hard coding or paper reasoning | strong (Opus) | about $0.40 |

---

## 5. Logs

Logs are JSON lines with `task_id`, `agent`, `model`, tokens and `cost_usd`
fields, written to the journal and to `data/logs/jarvis.jsonl` (rotated at
5 MB, 5 files). Secret values and secret-shaped strings are redacted.

```bash
journalctl -u jarvis -o cat | grep '"task_id": 12'
journalctl -u jarvis -o cat | grep '"level": "ERROR"'
```

Each task also keeps an event history (`/status <id>`).

---

## 6. System health and backups

### Uptime

- **Auto-restart:** the bot sends systemd a heartbeat every 30 seconds while
  Telegram polling works. If it crashes (`Restart=always`) or hangs and the
  heartbeat stops for 3 minutes (`WatchdogSec=180`), systemd restarts it.
  After an unexpected stop you get "JARVIS restarted after an unexpected
  stop" in Telegram.
- **5-minute health check:** the `jarvis-health.timer` runs
  `python -m jarvis health` as its own process. It checks the service, the
  heartbeat, Telegram, disk space (90%) and the age of the last backup (30
  hours). It messages you when something breaks, repeats at most hourly while
  it lasts, and sends one "recovered" message when it is fixed.
- **Whole server down:** nothing on the server can tell you then. Optionally
  set `[health] ping_url` to a free dead-man's-switch check (for example
  healthchecks.io). The health check pings it every 5 minutes, and the
  service alerts you when the pings stop. It is off until you set it.
- `/health` in Telegram: uptime, database size, disk, backups, next scheduled
  jobs, open tasks and spend.

### Backups

All state is one SQLite database: tasks, memory, approvals, costs, calendar,
drafts and projects. Every night at 03:00 (`[backup] time`) JARVIS writes a
zip with a consistent snapshot of it, `config.toml` and a manifest to
`data/backups/`. Secrets live only in `/etc/jarvis/jarvis.env` and are never
included. The code itself is backed up as this git repository.

- **Retention:** 7 daily and 4 weekly copies (`keep_daily`, `keep_weekly`).
- **Restore test:** every 28 days (`restore_test_days`), right after the
  backup, the newest copy is opened in a temporary folder and checked:
  integrity, schema version, config present, and row counts. The live
  database is never touched. You hear about it only if it fails; the weekly
  digest shows the last result.
- **Off-server copy (optional):** create a **private** repository, such as
  `jarvis-backups`, with a README, share it with the GitHub token, approve
  write access (`/plugin_approve github write`) and set
  `[backup] github_repo = "jarvis-backups"`. Each night the newest copies are
  committed to its `backups` branch, never `main`, as `latest.zip`,
  `daily/<weekday>.zip` and `weekly/week-<n>.zip`. Every older copy stays in
  git history, so nothing is deleted. JARVIS refuses to upload if the
  repository is public.
- Commands: `/backup_now`, `/backups`, `/restore_test`.

**Restore:**
```bash
sudo systemctl stop jarvis
cd /tmp && unzip -o /opt/jarvis/data/backups/daily/jarvis-YYYY-MM-DD.zip jarvis.db
sudo install -o jarvis -g jarvis -m 640 /tmp/jarvis.db /opt/jarvis/data/jarvis.db
sudo rm -f /opt/jarvis/data/jarvis.db-wal /opt/jarvis/data/jarvis.db-shm
sudo systemctl start jarvis
```
From GitHub, download `latest.zip` from the `backups` branch of your private
repository and use it the same way.

**Rebuild a server from scratch:** create a new server, repeat section 2,
then restore the database as above.

### Weekly cost digest

Every Monday at 09:00 (`[digest]`) you get spend for the last 7 days, the
month against the cap with a forecast, spend per agent (with agent caps) and
per model, the costliest tasks, task counts, and backup status. `/digest`
shows it any time. The 70% and 90% cap warnings still arrive as soon as they
happen.

---

## 7. Extending it

### Add a worker

1. Create `jarvis/workers/<name>.py` with a class that subclasses `Worker`
   (`jarvis/workers/base.py`), sets `name`, and implements
   `async run(task, ctx) -> WorkerOutcome`. Use `ctx.llm.call(...)` for every
   model call so the budget gate and cost log apply, and
   `ctx.request_approval(...)` for anything outward-facing or irreversible.
2. Register it in `build_services` in `jarvis/app.py`
   (`WorkerPool(..., {"general": GeneralWorker(), "<name>": YourWorker()})`).
3. Tasks with `owner_agent="<name>"` now go to it. Add tests with the fakes in
   `tests/fakes.py`; no API key is needed.

### Add a plug-in

1. Copy `jarvis/plugins/clock.py`. Describe each tool with a `ToolSpec`; mark
   tools that change anything outside JARVIS with `write=True`.
2. Register it in `build_services` (`plugins.register(...)`).
3. It stays **off** until you send `/plugin_approve <name> read`. Write tools
   need a separate `/plugin_approve <name> write`, and every write call still
   asks you through the approval gate.

### Add a risky action

Register an `ActionSpec` with a `Risk` level on the approval gate (see
`register_core_actions` in `jarvis/app.py`). Outward, irreversible and spend
actions never run without your explicit approval; approvals expire after
`[approval] expiry_hours`.

---

## 8. Commit hygiene

`hooks/commit-msg` and `hooks/pre-push` run `scripts/attribution_scan.py`,
which blocks commits and pushes that contain AI-assistant credit lines,
co-author trailers or assistant identities. The rules live in
`jarvis/attribution.py` and are shared with the GitHub client. Enable the
hooks in every clone of this repo:

```bash
git config core.hooksPath hooks
python scripts/attribution_scan.py history   # scan every commit
python scripts/attribution_scan.py tree      # scan all tracked files
```

---

## Project layout

```
config.toml            settings: models, prices, cap, thresholds (no secrets)
.env.example           names of the secret environment variables
jarvis/
  boss/                boss logic, triage, reports, Telegram layer
  core/                db + migrations, queue, router, budget, approval, memory, llm, scheduler
  schedule/            local calendar, schedule service, briefing, commands, Google interface
  github/              GitHub client with guardrails, plug-in, commands
  research/            web and paper search plug-ins, reader agents, research scout, /papers
  fiverr/              draft store, seller profile, Fiverr rule checks, commands
  devteam/             projects, milestones, approvals and commands for the dev team
  jobs/                job tracker: pipeline, deadline reminders, job watch, commands
  files/               files and notes: extraction, summaries, full-text search
  mail/                email triage: read-only Gmail client, sorting, reply drafts
  prep.py              study and internship prep commands (coach worker in workers/)
  web/                 dashboard: server, Telegram-code login, feed, and the HUD front end (static/)
  applications/        application helper: master CV, honesty check, document delivery
  health/              heartbeat and watchdog, health check, backups, weekly digest
  attribution.py       AI-attribution rules (hooks and GitHub client)
  workers/             worker interface, tool-loop base, general and schedule workers, pool
  plugins/             plug-in registry and the example clock plug-in
  app.py, __main__.py  wiring and entry point
scripts/               attribution scanner, hook installer, one-time Gmail sign-in, dashboard demo
hooks/                 git hooks
deploy/                setup, systemd units (bot, 5-minute health timer), restart, update, backup, CLI
tests/                 unit and smoke tests (mocked model and Telegram)
```

The schema lives in `jarvis/core/migrations/` as numbered SQL files. To move to
Postgres later, port those files and replace `core/db.py`; memory search uses
SQLite FTS5 and would move to Postgres full-text search.

---

## License

MIT © 2026 Jubayer. See [LICENSE](LICENSE).
