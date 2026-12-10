/* J.A.R.V.I.S. dashboard. Plain JavaScript, no external code.
   Every piece of text is inserted with textContent, never as HTML. */
"use strict";

const app = document.getElementById("app");
const SVG = "http://www.w3.org/2000/svg";
const S = { live: null, feedAfter: 0, replyTo: null, timers: [], tz: "UTC" };

// ---------- DOM helpers ----------
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false)
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  return el;
}
function s(tag, attrs, ...kids) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "text") el.textContent = v; else if (k === "class") el.setAttribute("class", v); else el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid) el.append(kid);
  return el;
}
const NAMES = { boss: "JARVIS", general: "Assistant", schedule: "Calendar", github: "GitHub", research: "Research",
  fiverr: "Fiverr", devteam: "Dev team", jobs: "Jobs", applications: "Applications", coach: "Coach", budget: "Budget" };
const AGENT_STATE = { idle: "free", working: "working", waiting: "needs you", queued: "next up" };
const TASK_STATUS = { queued: "waiting its turn", running: "working on it", needs_input: "needs your answer",
  awaiting_approval: "needs your OK", blocked_budget: "paused · budget", done: "done", failed: "failed", cancelled: "stopped" };
const RISK = { irreversible: "can't be undone", outward: "goes public", spend: "costs money", sensitive: "changes your calendar",
  read_only: "safe", reversible: "safe" };
const MILESTONE = { planned: "planned", awaiting_start: "needs your OK", in_progress: "building", awaiting_pr: "needs your OK",
  pr_open: "ready for review", needs_changes: "needs changes", skipped: "skipped" };
const EVENTS = { created: "created", running: "started", done: "finished", failed: "failed", cancelled: "stopped",
  queued: "back in line", needs_input: "asked you", awaiting_approval: "asked for your OK", blocked_budget: "paused · budget",
  tier: "model changed" };
const nice = (map, key) => map[key] || String(key || "").replace(/_/g, " ");
const clear = (el) => { while (el.firstChild) el.removeChild(el.firstChild); return el; };
const usd = (x) => (x == null ? "—" : x < 0.01 ? `$${Number(x).toFixed(4)}` : `$${Number(x).toFixed(2)}`);
function fmt(iso, opts) {
  if (!iso) return "";
  return new Intl.DateTimeFormat("en-GB", { timeZone: S.tz, ...opts }).format(new Date(iso));
}
const hhmm = (iso) => fmt(iso, { hour: "2-digit", minute: "2-digit", hour12: false });
const dayTime = (iso) => fmt(iso, { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false });
const dayOnly = (iso) => fmt(iso, { weekday: "short", day: "numeric", month: "short" });
function ago(iso) {
  const sec = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (sec < 60) return "just now";
  if (sec < 3600) return `${Math.floor(sec / 60)}m ago`;
  if (sec < 86400) return `${Math.floor(sec / 3600)}h ago`;
  return `${Math.floor(sec / 86400)}d ago`;
}
function toast(text) {
  const t = h("div", { class: "toast", text });
  document.body.append(t);
  setTimeout(() => t.remove(), 4200);
}

// ---------- API ----------
async function api(path, method = "GET", body) {
  const opts = { method, credentials: "same-origin", headers: {} };
  if (method !== "GET") { opts.headers["X-Jarvis"] = "1"; opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body || {}); }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (res.status === 401 && !path.startsWith("/api/login")) { showLogin(); throw new Error("login required"); }
  if (!res.ok) throw new Error((data && (data.error || data.message)) || `Error ${res.status}`);
  return data;
}
async function act(path, body, okText) {
  try { const r = await api(path, "POST", body); toast(r.result || okText || "Done"); refreshLive(); return r; }
  catch (e) { toast(e.message); }
}

// ---------- icons ----------
const ICONS = {
  hud: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zm0 5a4 4 0 1 1 0 8 4 4 0 0 1 0-8z",
  ops: "M4 6h16M4 12h16M4 18h10",
  spend: "M5 20V10M10 20V4M15 20v-7M20 20v-12",
  calendar: "M4 6h16v14H4zM4 10h16M9 3v5M15 3v5",
  jobs: "M4 8h16v11H4zM9 8V5h6v3M4 13h16",
  drafts: "M4 6h16v12H4zM4 7l8 6 8-6",
  memory: "M5 6c0-2 14-2 14 0v12c0 2-14 2-14 0zM5 6c0 2 14 2 14 0M5 12c0 2 14 2 14 0",
  files: "M3 7h7l2 2h9v10H3z",
  plugins: "M9 3v5M15 3v5M6 8h12v4a6 6 0 0 1-12 0zM12 18v3",
  systems: "M3 12h4l2-6 4 12 2-6h6",
};
function icon(name) {
  return s("svg", { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "1.5", "stroke-linecap": "round", "stroke-linejoin": "round" },
    s("path", { d: ICONS[name] }));
}
function mark(size = 40) {
  return s("svg", { class: "mark", viewBox: "0 0 64 64", width: size, height: size },
    s("circle", { cx: 32, cy: 32, r: 28, fill: "none", stroke: "#3ee8ff", "stroke-width": 2, opacity: 0.5 }),
    s("circle", { cx: 32, cy: 32, r: 20, fill: "none", stroke: "#3ee8ff", "stroke-width": 3, "stroke-dasharray": "8 5" }),
    s("circle", { cx: 32, cy: 32, r: 8, fill: "#3ee8ff" }));
}

// ---------- shell & routing ----------
const ROUTES = [
  ["hud", "Home"], ["ops", "Tasks"], ["spend", "Money"], ["calendar", "Calendar"], ["jobs", "Jobs"],
  ["drafts", "Drafts"], ["memory", "Memory"], ["files", "Files"], ["plugins", "Add-ons"], ["systems", "System"],
];
function stopTimers() { S.timers.forEach(clearInterval); S.timers = []; }
function every(ms, fn) { fn(); S.timers.push(setInterval(fn, ms)); }

function shell(active, view) {
  const rail = h("nav", { class: "rail" }, mark(),
    ROUTES.map(([id, label]) => h("a", { href: `#/${id}`, class: id === active ? "on" : "", title: label }, icon(id), label)),
    h("div", { class: "spacer" }),
    h("a", { href: "#", title: "Sign out", onclick: async (e) => { e.preventDefault(); await api("/api/logout", "POST"); showLogin(); } }, icon("systems"), "Sign out"));
  const clockT = h("div", { class: "t", text: "--:--" }), clockD = h("div", { class: "d", text: "" });
  const status = h("div", { class: "status" }, h("span", { class: "dot" }), "Online");
  const top = h("header", { class: "top" },
    h("div", { class: "wordmark", text: "J.A.R.V.I.S." }), status,
    h("div", { class: "clock" }, clockT, clockD));
  S.clock = { t: clockT, d: clockD, status };
  clear(app).append(h("div", { class: "shell" }, rail, h("main", { class: "main" }, top, view)));
}
function tickClock() {
  if (!S.clock) return;
  S.clock.t.textContent = fmt(new Date().toISOString(), { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
  S.clock.d.textContent = fmt(new Date().toISOString(), { weekday: "long", day: "numeric", month: "long" }) +
    ` · ${S.tz.split("/").pop().replace(/_/g, " ")} time`;
}
function panel(title, cls, ...body) {
  const count = h("span", { class: "count" });
  const content = h("div", {}, ...body);
  const el = h("section", { class: `panel ${cls}` }, h("h2", {}, title, count), content);
  el.content = content; el.count = count;
  return el;
}

async function route() {
  stopTimers();
  const id = (location.hash.replace(/^#\/?/, "") || "hud").split("/")[0];
  const view = VIEWS[id] || VIEWS.hud;
  try {
    const status = await api("/api/login/status");
    if (!status.logged_in) return showLogin();
  } catch (e) { return; }
  await refreshLive(true);
  const container = h("div", {});
  shell(id, container);
  every(1000, tickClock);
  await view(container);
}
window.addEventListener("hashchange", route);

async function refreshLive(quiet) {
  try {
    S.live = await api("/api/live");
    S.tz = S.live.timezone || "UTC";
    if (S.clock) { S.clock.status.className = "status"; }
    if (S.onLive) S.onLive(S.live);
  } catch (e) {
    if (S.clock) { S.clock.status.className = "status off"; }
    if (!quiet) toast(e.message);
  }
}

// ---------- login ----------
function showLogin() {
  stopTimers();
  S.onLive = null;
  const msg = h("div", { class: "msg-line" });
  const code = h("input", { class: "code", inputmode: "numeric", maxlength: "6", placeholder: "••••••", autocomplete: "one-time-code" });
  const verify = async () => {
    try { await api("/api/login/verify", "POST", { code: code.value }); route(); }
    catch (e) { msg.textContent = e.message; }
  };
  code.addEventListener("keydown", (e) => { if (e.key === "Enter") verify(); });
  clear(app).append(h("div", { class: "login" },
    reactorSvg(0, 0, 0, true),
    h("div", { class: "wordmark", text: "J.A.R.V.I.S." }),
    h("div", { class: "sub", text: "Hello. Let's make sure it's you." }),
    h("button", { class: "btn", text: "Send me a code on Telegram", onclick: async () => {
      try { const r = await api("/api/login/request", "POST"); msg.textContent = r.message; code.focus(); }
      catch (e) { msg.textContent = e.message; }
    } }),
    code,
    h("button", { class: "btn go", text: "Sign in", onclick: verify }),
    msg));
}

// ---------- reactor (budget gauge) ----------
function reactorSvg(spent, cap, forecast, idle) {
  const pct = cap ? Math.min(1, spent / cap) : 0;
  const r = 104, c = 2 * Math.PI * r;
  const color = pct >= 0.9 ? "#ff4d5e" : pct >= 0.7 ? "#ffb020" : "#3ee8ff";
  const ticks = [];
  for (let i = 0; i < 72; i++) {
    const a = (i / 72) * 2 * Math.PI, long = i % 6 === 0;
    const r1 = 128, r2 = long ? 118 : 123;
    ticks.push(s("line", { x1: 150 + r1 * Math.sin(a), y1: 150 - r1 * Math.cos(a), x2: 150 + r2 * Math.sin(a), y2: 150 - r2 * Math.cos(a),
      stroke: "#3ee8ff", "stroke-width": long ? 1.5 : 0.8, opacity: long ? 0.7 : 0.35 }));
  }
  const fc = cap ? Math.min(1, forecast / cap) : 0;
  return s("svg", { viewBox: "0 0 300 300", width: idle ? 220 : 300 },
    s("defs", {}, s("radialGradient", { id: "core" },
      s("stop", { offset: "0%", "stop-color": "#bff9ff", "stop-opacity": "0.9" }),
      s("stop", { offset: "45%", "stop-color": "#3ee8ff", "stop-opacity": "0.35" }),
      s("stop", { offset: "100%", "stop-color": "#3ee8ff", "stop-opacity": "0" }))),
    s("g", { class: "ring-spin" }, ...ticks),
    s("circle", { cx: 150, cy: 150, r: 140, fill: "none", stroke: "#3ee8ff", opacity: 0.15 }),
    s("g", { class: "ring-spin rev" }, s("circle", { cx: 150, cy: 150, r: 92, fill: "none", stroke: "#3ee8ff", "stroke-width": 1, "stroke-dasharray": "2 10", opacity: 0.6 })),
    s("g", { class: "ring-spin fast" }, s("circle", { cx: 150, cy: 150, r: 80, fill: "none", stroke: "#3ee8ff", "stroke-width": 6, "stroke-dasharray": "30 22", opacity: 0.18 })),
    s("circle", { cx: 150, cy: 150, r, fill: "none", stroke: "rgba(62,232,255,0.12)", "stroke-width": 8 }),
    !idle && fc > pct ? s("circle", { cx: 150, cy: 150, r, fill: "none", stroke: color, "stroke-width": 8, opacity: 0.25,
      "stroke-dasharray": `${fc * c} ${c}`, transform: "rotate(-90 150 150)" }) : null,
    s("circle", { cx: 150, cy: 150, r, fill: "none", stroke: color, "stroke-width": 8, "stroke-linecap": "round",
      "stroke-dasharray": `${pct * c} ${c}`, transform: "rotate(-90 150 150)" }),
    s("circle", { cx: 150, cy: 150, r: 62, fill: "url(#core)" }),
    idle ? null : s("text", { x: 150, y: 150, "text-anchor": "middle", class: "big", text: usd(spent) }),
    idle ? null : s("text", { x: 150, y: 176, "text-anchor": "middle", class: "small", text: `of ${usd(cap)} · ${Math.round(pct * 100)}%` }));
}

// ---------- agent network ----------
function networkSvg(agents) {
  const W = 680, H = 360, cx = W / 2, cy = H / 2 - 6;
  const links = [], nodes = [];
  const n = Math.max(agents.length, 1);
  agents.forEach((a, i) => {
    const ang = -Math.PI / 2 + (i / n) * 2 * Math.PI;
    const x = cx + 255 * Math.cos(ang), y = cy + 122 * Math.sin(ang);
    links.push(s("line", { class: `link ${a.state}`, x1: cx, y1: cy, x2: x, y2: y }));
    const sub = a.state === "idle" ? "free" : `${nice(AGENT_STATE, a.state)}${a.tasks > 1 ? ` · ${a.tasks}` : ""}`;
    const g = s("g", { class: `node ${a.state}`, transform: `translate(${x} ${y})` },
      s("circle", { class: "halo", r: 20 }),
      s("circle", { class: "core", r: 18 }),
      s("circle", { r: 4, fill: a.state === "idle" ? "#3a5866" : a.state === "waiting" ? "#ffb020" : "#3ee8ff" }),
      s("text", { y: 38, "text-anchor": "middle", text: nice(NAMES, a.name) }),
      s("text", { class: "sub", y: 54, "text-anchor": "middle", text: sub }));
    const title = s("title", { text: a.description }); g.append(title);
    nodes.push(g);
  });
  const busy = agents.some((a) => a.state === "working");
  const boss = s("g", { class: "node boss " + (busy ? "working" : ""), transform: `translate(${cx} ${cy})` },
    s("circle", { class: "halo", r: 26 }),
    s("circle", { class: "core", r: 28 }),
    s("circle", { r: 9, fill: "#3ee8ff" }),
    s("text", { y: 52, "text-anchor": "middle", text: "JARVIS" }));
  return s("svg", { viewBox: `0 0 ${W} ${H}` },
    s("ellipse", { cx, cy, rx: 255, ry: 122, fill: "none", stroke: "rgba(62,232,255,0.08)", "stroke-dasharray": "3 6" }),
    ...links, ...nodes, boss);
}

// ---------- shared renderers ----------
function taskItem(t, withActions) {
  const cls = t.status === "running" ? "item working scan" : ["needs_input", "awaiting_approval"].includes(t.status) ? "item waiting" :
    ["failed", "blocked_budget"].includes(t.status) ? "item bad" : "item";
  const statusTag = h("span", { class: "tag " + (t.status === "running" ? "" : t.status === "done" ? "green" :
    ["failed", "blocked_budget", "cancelled"].includes(t.status) ? "red" : ["needs_input", "awaiting_approval"].includes(t.status) ? "amber" : "dim"), text: nice(TASK_STATUS, t.status) });
  const row = h("div", { class: cls },
    h("div", { class: "row" }, h("span", { class: "mono muted", text: `#${t.id}` }), h("span", { class: "title", text: t.title }), statusTag),
    h("div", { class: "meta", text: [nice(NAMES, t.agent), t.cost ? `${usd(t.cost)} so far` : t.estimate ? `about ${usd(t.estimate)}` : "",
      t.deadline ? `due ${t.deadline}` : ""].filter(Boolean).join(" · ") }),
    t.question ? h("pre", { text: `❓ ${t.question}` }) : null);
  if (withActions) row.append(h("div", { class: "actions" },
    h("a", { class: "btn small", href: `#/ops/${t.id}`, text: "Details" })));
  return row;
}
function approvalItem(a) {
  return h("div", { class: "item waiting" },
    h("div", { class: "row" }, h("span", { class: "tag amber", text: nice(RISK, a.risk) }),
      h("span", { class: "meta", text: `${nice(NAMES, a.by.split(" ")[0])} asks · until ${dayTime(a.expires_at)}` })),
    h("pre", { text: a.summary }),
    h("div", { class: "actions" },
      h("button", { class: "btn go", text: "Yes, do it", onclick: () => act(`/api/approvals/${a.id}`, { approve: true }) }),
      h("button", { class: "btn stop", text: "No", onclick: () => act(`/api/approvals/${a.id}`, { approve: false }) })));
}
function bars(rows, key = "cost", label = (n) => n) {
  const max = Math.max(...rows.map((r) => r.cap || r[key] || 0), 0.0001);
  return h("div", { class: "bars" }, rows.map((r) => {
    const fill = h("div", { class: "fill" }); fill.style.width = `${Math.min(100, ((r[key] || 0) / max) * 100)}%`;
    return h("div", { class: "bar" },
      h("div", { class: "lbl" }, h("span", { text: label((r.name || "").replace("claude-", "")) }),
        h("span", { class: "muted", text: `${usd(r[key])}${r.cap ? ` of ${usd(r.cap)}` : ""}${r.calls ? ` · ${r.calls} ${r.calls === 1 ? "call" : "calls"}` : ""}` })),
      h("div", { class: "track" }, fill));
  }));
}

// ---------- HUD ----------
async function hud(root) {
  const hero = h("div", { class: "hero" });
  const reactor = panel("Money this month", "span-4 reactor");
  const network = panel("My team", "span-8 net");
  const ops = panel("Working on", "span-7");
  const auth = panel("Needs your OK", "span-5");
  const today = panel("Today", "span-12");
  const comms = panel("Talk to JARVIS", "span-7");
  const sched = panel("Coming up", "span-5");
  const project = panel("Current project", "span-6");
  const systems = panel("System", "span-6");

  // comms: feed + chat
  const log = h("div", { class: "log" });
  const replying = h("div", { class: "replying" });
  const input = h("input", { placeholder: "Ask me anything, or give me a task…", maxlength: "4000" });
  const send = async () => {
    const text = input.value.trim(); if (!text) return;
    input.value = "";
    try { await api("/api/message", "POST", { text, reply_to: S.replyTo }); S.replyTo = null; replying.textContent = ""; pollFeed(); }
    catch (e) { toast(e.message); }
  };
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") send(); });
  clear(comms.content).append(h("div", { class: "comms" }, log, replying,
    h("div", { class: "compose" }, input, h("button", { class: "btn", text: "Send", onclick: send }))));
  S.feedAfter = 0;
  async function pollFeed() {
    try {
      const items = await api(`/api/feed?after=${S.feedAfter}`);
      for (const m of items) {
        S.feedAfter = Math.max(S.feedAfter, m.id);
        const me = m.text.startsWith("› ");
        const node = h("div", { class: "msg" + (me ? " me" : "") },
          h("span", { class: "when", text: `${me ? "You" : "JARVIS"} · ${dayTime(m.at)}` }),
          h("div", { class: "text", text: me ? m.text.slice(2) : m.text }));
        const actions = h("div", { class: "actions" });
        for (const [label, data] of m.buttons || []) {
          const [kind, id, choice] = data.split(":");
          if (kind === "appr") actions.append(h("button", { class: "btn small " + (choice === "yes" ? "go" : "stop"),
            text: choice === "yes" ? "Yes, do it" : "No", onclick: () => act(`/api/approvals/${id}`, { approve: choice === "yes" }) }));
        }
        if (m.text.startsWith("❓") && m.telegram_id) actions.append(h("button", { class: "btn small", text: "Reply",
          onclick: () => { S.replyTo = m.telegram_id; replying.textContent = `Replying to: ${m.text.slice(0, 80)}`; input.focus(); } }));
        if (actions.childNodes.length) node.append(actions);
        log.append(node);
      }
      if (items.length) log.scrollTop = log.scrollHeight;
    } catch (e) { /* shown by status light */ }
  }

  S.onLive = (L) => {
    clear(hero).append(greeting(L));
    clear(reactor.content).append(reactorSvg(L.spend.spent, L.spend.cap, L.spend.forecast),
      h("div", { class: "legend" },
        h("span", {}, "By month end ", h("b", { text: usd(L.spend.forecast) })),
        h("span", {}, "Left ", h("b", { text: usd(Math.max(0, L.spend.cap - L.spend.spent)) }))));
    clear(network.content).append(networkSvg(L.agents));
    const busy = L.agents.filter((a) => a.state !== "idle").length;
    network.count.textContent = busy ? `${busy} busy` : "everyone free";

    const running = L.tasks;
    ops.count.textContent = `${running.length}`;
    clear(ops.content).append(running.length ? h("div", { class: "list" }, running.slice(0, 8).map((t) => taskItem(t, true)))
      : h("div", { class: "empty", text: "Nothing in progress. I'm free." }));

    auth.count.textContent = `${L.approvals.length}`;
    clear(auth.content).append(L.approvals.length ? h("div", { class: "list" }, L.approvals.map(approvalItem))
      : h("div", { class: "empty", text: "Nothing needs your OK." }));

    clear(today.content).append(timeline(L));
    clear(sched.content).append(L.upcoming.length ? h("div", { class: "list" }, L.upcoming.slice(0, 7).map((j) =>
      h("div", { class: "item" }, h("div", { class: "row" }, h("span", { class: "mono", text: dayTime(j.at) }),
        h("span", { text: JOB_LABELS[j.kind] || j.kind })),
        j.kind === "reminder" && j.text ? h("div", { class: "meta", text: j.text }) : null)))
      : h("div", { class: "empty", text: "Nothing coming up." }));

    const P = L.project;
    clear(project.content).append(P ? h("div", {},
      h("div", { class: "row" }, h("span", { class: "title", text: P.name }), h("span", { class: "tag", text: P.status })),
      h("div", { class: "meta", text: P.repo }),
      h("div", { class: "list" }, P.milestones.map((m) => h("div", { class: "item" + (m.status === "in_progress" ? " working scan" : m.status.startsWith("awaiting") ? " waiting" : "") },
        h("div", { class: "row" }, h("span", { class: "muted", text: `${m.idx}.` }), h("span", { text: m.title }),
          h("span", { class: "tag " + (m.status === "pr_open" ? "green" : m.status.startsWith("awaiting") ? "amber" : "dim"), text: nice(MILESTONE, m.status) })),
        m.pr ? h("a", { href: m.pr, target: "_blank", rel: "noopener noreferrer", class: "meta", text: m.pr }) : null))))
      : h("div", { class: "empty", text: "No project right now." }));

    const on = L.plugins.filter((p) => p.read).length;
    const b = L.health.backup;
    clear(systems.content).append(h("div", { class: "stats" },
      stat(L.health.started_at ? ago(L.health.started_at).replace(" ago", "") : "—", "Running for"),
      stat(b ? ago(b.at) : "never", "Last backup"),
      stat(`${on} of ${L.plugins.length}`, "Add-ons on"),
      stat(`${L.tasks.length}`, "Open tasks")));
  };

  clear(root).append(hero, h("div", { class: "grid" }, reactor, network, ops, auth, today, comms, h("div", { class: "span-5", }, sched, h("div", { class: "grid", }, project, systems))));
  // project/systems inside the right column stack full width
  project.className = "panel span-12"; systems.className = "panel span-12";
  sched.style.marginBottom = "14px";
  S.onLive(S.live);
  every(4000, () => refreshLive(true));
  every(3000, pollFeed);
}
const JOB_LABELS = { briefing: "Morning briefing", email: "Email check", digest: "Weekly digest", jobwatch: "Job watch",
  pr_review: "PR review", backup: "Backup", scout: "Research scout", reminder: "Reminder" };
function greeting(L) {
  const hour = Number(new Intl.DateTimeFormat("en-GB", { timeZone: S.tz, hour: "numeric", hour12: false }).format(new Date()));
  const hello = hour < 5 ? "Working late" : hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  const parts = [];
  const okCount = L.approvals.length, questions = L.tasks.filter((t) => t.status === "needs_input").length;
  const working = L.tasks.filter((t) => t.status === "running").length, queued = L.tasks.filter((t) => t.status === "queued").length;
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  if (okCount) parts.push(h("span", { class: "warn", text: `${plural(okCount, "thing needs", "things need")} your OK` }));
  if (questions) parts.push(h("span", { class: "warn", text: `${plural(questions, "question", "questions")} for you` }));
  if (working) parts.push(`${plural(working, "task", "tasks")} in progress`);
  if (queued) parts.push(`${queued} waiting`);
  if (!parts.length) parts.push("All quiet. Nothing needs you.");
  parts.push(`${usd(L.spend.spent)} of ${usd(L.spend.cap)} spent this month`);
  const line = h("div", { class: "line" });
  parts.forEach((p, i) => { if (i) line.append(" · "); line.append(p); });
  return h("div", {}, h("div", { class: "greet" }, `${hello}, `, h("b", { text: L.owner }), "."), line);
}
function stat(v, l) { return h("div", { class: "stat" }, h("div", { class: "v", text: v }), h("div", { class: "l", text: l })); }

function timeline(L) {
  const tl = h("div", { class: "timeline" });
  const parts = (iso) => {
    const p = new Intl.DateTimeFormat("en-GB", { timeZone: S.tz, hour: "numeric", minute: "numeric", hour12: false }).formatToParts(new Date(iso));
    const get = (t) => Number((p.find((x) => x.type === t) || {}).value || 0);
    return (get("hour") % 24) + get("minute") / 60;
  };
  for (let hr = 0; hr < 24; hr += 2) { const m = h("div", { class: "hour", text: String(hr).padStart(2, "0") }); m.style.left = `${(hr / 24) * 100}%`; tl.append(m); }
  for (const e of L.today) {
    const startH = e.all_day ? 0 : parts(e.start), endH = e.all_day ? 24 : Math.max(parts(e.end), startH + 0.5);
    const ev = h("div", { class: "ev" + (e.kind === "deadline" ? " deadline" : ""), title: e.title, text: e.title });
    ev.style.left = `${(startH / 24) * 100}%`; ev.style.width = `${Math.max(2, ((endH - startH) / 24) * 100)}%`;
    tl.append(ev);
  }
  const now = h("div", { class: "now" }); now.style.left = `${(parts(L.now) / 24) * 100}%`; tl.append(now);
  return h("div", {}, h("div", { class: "meta", text: L.today.length ? `${L.today.length} on the calendar · ${L.local_date}` : `Nothing on the calendar · ${L.local_date}` }), tl);
}

// ---------- other views ----------
async function opsView(root) {
  const id = location.hash.split("/")[2];
  if (id) return taskDetail(root, id);
  const filter = h("select", { class: "field" }, [["open", "Open"], ["all", "Everything"], ["done", "Done"], ["failed", "Failed"],
    ["cancelled", "Stopped"]].map(([v, label]) => h("option", { value: v, text: label })));
  const list = h("div", { class: "list" });
  const load = async () => {
    const tasks = await api(`/api/tasks?status=${filter.value}`);
    clear(list).append(tasks.length ? tasks.map((t) => taskItem(t, true)) : h("div", { class: "empty", text: "No tasks here." }));
  };
  filter.addEventListener("change", load);
  root.append(panel("Tasks", "span-12", h("div", { class: "toolbar" }, filter), list));
  every(5000, load);
}
async function taskDetail(root, id) {
  const t = await api(`/api/tasks/${id}`);
  const tierSel = h("select", { class: "field" }, [["haiku", "Haiku · cheapest"], ["sonnet", "Sonnet · balanced"],
    ["opus", "Opus · strongest"]].map(([v, label]) => h("option", { value: v, text: label })));
  root.append(h("div", { class: "grid" },
    panel(`Task #${t.id}`, "span-8",
      h("div", { class: "row" }, h("span", { class: "title", text: t.title }), h("span", { class: "tag", text: nice(TASK_STATUS, t.status) })),
      h("div", { class: "meta", text: `${nice(NAMES, t.agent)} · ${t.model} · ${usd(t.cost)} so far` }),
      h("h2", { text: "What I was asked" }), h("pre", { class: "pre", text: t.description }),
      t.result ? h("div", {}, h("h2", { text: "Result" }), h("pre", { class: "pre", text: t.result })) : null,
      t.error ? h("div", {}, h("h2", { text: "Error" }), h("pre", { class: "pre", text: t.error })) : null),
    panel("Actions", "span-4",
      h("div", { class: "list" },
        h("button", { class: "btn stop", text: "Stop it", onclick: () => act(`/api/tasks/${t.id}`, { action: "cancel" }) }),
        h("button", { class: "btn", text: "Try again", onclick: () => act(`/api/tasks/${t.id}`, { action: "retry" }) }),
        h("div", { class: "toolbar" }, tierSel, h("button", { class: "btn", text: "Change model", onclick: () => act(`/api/tasks/${t.id}`, { action: "tier", tier: tierSel.value }) })),
        h("a", { class: "btn", href: "#/ops", text: "Back" })),
      h("h2", { text: "History" }),
      h("div", { class: "list" }, t.events.map((e) => h("div", { class: "item" }, h("div", { class: "row" },
        h("span", { class: "tag dim", text: nice(EVENTS, e.event) }), h("span", { class: "meta", text: dayTime(e.created_at) })),
        e.detail && !e.detail.startsWith("status=") ? h("div", { class: "meta", text: e.detail }) : null))))));
}

async function spendView(root) {
  const d = await api("/api/spend");
  const pct = d.cap ? (d.spent / d.cap) * 100 : 0;
  const W = 640, H = 200, pad = 24, maxv = Math.max(...d.daily.map((x) => x.cost), 0.01);
  const bw = d.daily.length ? (W - pad * 2) / d.daily.length : 0;
  const chart = s("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none" },
    s("defs", {}, s("linearGradient", { id: "colfill", x1: 0, y1: 0, x2: 0, y2: 1 },
      s("stop", { offset: "0%", "stop-color": "#3ee8ff" }), s("stop", { offset: "100%", "stop-color": "#3ee8ff", "stop-opacity": "0.15" }))),
    s("line", { class: "axis", x1: pad, y1: H - pad, x2: W - pad, y2: H - pad }),
    ...d.daily.map((x, i) => {
      const bh = ((H - pad * 2) * x.cost) / maxv;
      return s("g", {}, s("rect", { class: "col", x: pad + i * bw + 2, y: H - pad - bh, width: Math.max(2, bw - 4), height: bh },
        s("title", { text: `${x.day}: ${usd(x.cost)}` })),
        i % Math.ceil(d.daily.length / 8 || 1) === 0 ? s("text", { x: pad + i * bw + 2, y: H - 8, text: x.day.slice(5) }) : null);
    }));
  root.append(h("div", { class: "grid" },
    panel("This month", "span-12", h("div", { class: "stats" },
      stat(usd(d.spent), "Spent"), stat(usd(d.cap), "Monthly limit"), stat(`${pct.toFixed(1)}%`, "Used"),
      stat(usd(d.forecast), "By month end"), stat(usd(Math.max(0, d.cap - d.spent)), "Left"))),
    panel("Last 30 days", "span-12 chart", d.daily.length ? chart : h("div", { class: "empty", text: "No spend yet." })),
    panel("By helper", "span-6", d.by_agent.length ? bars(d.by_agent, "cost", (n) => nice(NAMES, n)) : h("div", { class: "empty", text: "No spend yet." })),
    panel("By model", "span-6", d.by_model.length ? bars(d.by_model) : h("div", { class: "empty", text: "No spend yet." })),
    panel("Most expensive tasks", "span-12", h("div", { class: "scroll-x" }, h("table", { class: "data" },
      h("tr", {}, ["Task", "Helper", "Cost"].map((x) => h("th", { text: x }))),
      d.top_tasks.map((t) => h("tr", {}, h("td", {}, h("a", { href: `#/ops/${t.id}`, text: `#${t.id} ${t.title}` })),
        h("td", { text: nice(NAMES, t.agent) }), h("td", { class: "mono", text: usd(t.cost) }))))))));
}

async function calendarView(root) {
  const d = await api("/api/agenda?days=21");
  const byDay = {};
  for (const e of d.events) (byDay[dayOnly(e.start)] = byDay[dayOnly(e.start)] || []).push(e);
  root.append(h("div", { class: "grid" },
    panel("Next 3 weeks", "span-8", Object.keys(byDay).length ? h("div", { class: "list" }, Object.entries(byDay).map(([day, evs]) =>
      h("div", { class: "item" }, h("div", { class: "title", text: day }), evs.map((e) => h("div", { class: "row" },
        h("span", { class: "mono", text: e.all_day ? "all day" : `${hhmm(e.start)}–${hhmm(e.end)}` }),
        h("span", { text: e.title }), h("span", { class: "tag " + (e.kind === "deadline" ? "amber" : "dim"), text: e.category }))))))
      : h("div", { class: "empty", text: "Nothing scheduled." })),
    panel("Reminders", "span-4", d.reminders.length ? h("div", { class: "list" }, d.reminders.map((r) =>
      h("div", { class: "item" }, h("div", { class: "mono", text: dayTime(r.at) }), h("div", { text: r.text }))))
      : h("div", { class: "empty", text: "No reminders." }))));
}

async function jobsView(root) {
  const jobs = await api("/api/jobs");
  const lanes = ["suggested", "interested", "applying", "applied", "interview", "offer"];
  const LANES = { suggested: "Suggested", interested: "Interested", applying: "Applying", applied: "Applied", interview: "Interview", offer: "Offer" };
  root.append(panel("Jobs", "span-12", jobs.length ? h("div", { class: "pipeline" }, lanes.map((lane) =>
    h("div", { class: "lane" }, h("h3", { text: `${LANES[lane]} · ${jobs.filter((j) => j.status === lane).length}` }),
      jobs.filter((j) => j.status === lane).map((j) => h("div", { class: "card" },
        h("div", { class: "t", text: j.role }), h("div", { text: j.company }),
        h("div", { class: "m", text: [j.location, j.deadline && `due ${j.deadline}`, j.fit && `fit ${j.fit}/5`].filter(Boolean).join(" · ") }),
        j.fit_reason ? h("div", { class: "m", text: j.fit_reason }) : null,
        j.url ? h("a", { href: j.url, target: "_blank", rel: "noopener noreferrer", class: "m", text: "posting ↗" }) : null)))))
    : h("div", { class: "empty", text: "No jobs tracked yet." })));
}

async function draftsView(root) {
  const drafts = await api("/api/drafts");
  root.append(panel("Drafts — you send these yourself", "span-12", drafts.length ? h("div", { class: "list" }, drafts.map((d) =>
    h("div", { class: "item" },
      h("div", { class: "row" }, h("span", { class: "mono muted", text: `#${d.id}` }), h("span", { class: "tag", text: d.channel }),
        h("span", { class: "tag dim", text: d.kind }), h("span", { class: "title", text: d.title }),
        d.recipient ? h("span", { class: "meta", text: d.recipient }) : null, h("span", { class: "tag " + (d.status === "sent" ? "green" : "dim"), text: d.status })),
      h("pre", { text: d.body }),
      h("div", { class: "actions" }, h("button", { class: "btn small", text: "Copy", onclick: async () => {
        try { await navigator.clipboard.writeText(d.body); toast("Copied."); } catch (e) { toast("Copy is blocked here; select the text instead."); }
      } })))))
    : h("div", { class: "empty", text: "No drafts yet." })));
}

async function memoryView(root) {
  const q = h("input", { class: "field", placeholder: "Search memory…" });
  const list = h("div", { class: "list" });
  const load = async () => {
    const notes = await api(`/api/notes?q=${encodeURIComponent(q.value)}`);
    clear(list).append(notes.length ? notes.map((n) => h("div", { class: "item" },
      h("div", { class: "row" }, h("span", { class: "tag dim", text: n.kind }), h("span", { class: "title", text: n.title }), h("span", { class: "meta", text: dayOnly(n.created_at) })),
      h("pre", { text: n.body }))) : h("div", { class: "empty", text: "Nothing found." }));
  };
  q.addEventListener("keydown", (e) => { if (e.key === "Enter") load(); });
  root.append(panel("Memory", "span-12", h("div", { class: "toolbar" }, q, h("button", { class: "btn", text: "Search", onclick: load })), list));
  load();
}

async function filesView(root) {
  const files = await api("/api/files");
  root.append(panel("Files", "span-12", files.length ? h("div", { class: "scroll-x" }, h("table", { class: "data" },
    h("tr", {}, ["#", "Name", "Folder", "Size", "Summary", "Added"].map((x) => h("th", { text: x }))),
    files.map((f) => h("tr", {}, h("td", { class: "mono", text: f.id }), h("td", { text: f.name }), h("td", {}, h("span", { class: "tag dim", text: f.folder })),
      h("td", { class: "mono", text: `${Math.round(f.size / 1024)} KB` }), h("td", { text: f.summary || "—" }), h("td", { class: "mono", text: dayOnly(f.created_at) })))))
    : h("div", { class: "empty", text: "No files. Send a document to the bot on Telegram." })));
}

async function pluginsView(root) {
  const plugins = await api("/api/plugins");
  root.append(panel("Add-ons — nothing runs until you turn it on", "span-12", h("div", { class: "list" }, plugins.map((p) =>
    h("div", { class: "item" + (p.read ? " working" : "") },
      h("div", { class: "row" }, h("span", { class: "title mono", text: p.name }),
        h("span", { class: "tag " + (p.write ? "amber" : p.read ? "green" : "dim"), text: p.write ? "on · can make changes" : p.read ? "on" : "off" })),
      h("div", { class: "meta", text: p.description }),
      h("div", { class: "actions" },
        !p.read ? h("button", { class: "btn go small", text: "Turn on", onclick: async () => { await act(`/api/plugins/${p.name}`, { action: "read" }); route(); } }) : null,
        p.read && !p.write && p.write_tools ? h("button", { class: "btn small", text: "Allow changes", onclick: async () => { await act(`/api/plugins/${p.name}`, { action: "write" }); route(); } }) : null,
        p.read ? h("button", { class: "btn stop small", text: "Turn off", onclick: async () => { await act(`/api/plugins/${p.name}`, { action: "revoke" }); route(); } }) : null))))));
}

async function systemsView(root) {
  const d = await api("/api/health");
  root.append(h("div", { class: "grid" },
    panel("How I'm doing", "span-6", h("pre", { class: "pre", text: d.text })),
    panel("Weekly digest", "span-6", h("pre", { class: "pre", text: d.digest }))));
}

const VIEWS = { hud, ops: opsView, spend: spendView, calendar: calendarView, jobs: jobsView, drafts: draftsView,
  memory: memoryView, files: filesView, plugins: pluginsView, systems: systemsView };

route();
