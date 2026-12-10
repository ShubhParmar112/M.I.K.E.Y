// Renders what wire.js yields. All text goes in through textContent: replies,
// previews and memories can contain text written by strangers.

import * as wire from "./wire.js";

const $ = (id) => document.getElementById(id);
const VIEWS = ["chat", "approvals", "memory", "traces", "status"];
const POLL_MS = 4000;

/** el("p.muted", "text") or el("button", {type: "button", onclick}, child, child) */
function el(spec, ...rest) {
  const [tag, ...classes] = spec.split(".");
  const node = document.createElement(tag);
  node.className = classes.join(" ");
  if (rest[0]?.constructor === Object) Object.assign(node, rest.shift());
  node.append(...rest.filter((c) => c !== null && c !== undefined && c !== ""));
  return node;
}

const when = (ts) =>
  new Date(ts).toLocaleString([], { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });

function notice(text) {
  $("notice").hidden = !text;
  $("notice").textContent = text;
}

/** Run something that talks to the gateway, and say plainly when it cannot. */
async function guarded(work) {
  try {
    const result = await work();
    if ($("notice").dataset.kind === "offline") notice("");
    delete $("notice").dataset.kind;
    return result;
  } catch (err) {
    if (err instanceof wire.Unpaired) {
      show("pair");
    } else {
      $("notice").dataset.kind = "offline";
      notice(
        err instanceof TypeError
          ? "Can't reach Mikey. Check that your computer is on and mikey serve is running."
          : err.message,
      );
    }
    return undefined;
  }
}

// --- approval cards ---

/** One card, used in the conversation and in the Approvals view. */
function approvalCard(card, onDone = () => {}) {
  const preview = card.preview;
  const args = JSON.stringify(card.args ?? {}, null, 2);
  const buttons = el("div.actions");
  const node = el(
    "article.card",
    el("h2", `Approve ${card.tool}?`),
    preview?.summary ? el("p", preview.summary) : null,
    preview?.destructive
      ? el("p.bad", preview.reversible ? "Destructive: this overwrites or deletes something." : "Destructive: this can't be undone.")
      : null,
    !preview || !preview.simulated ? el("p.warn", "Not simulated, so its exact effect is unknown.") : null,
    preview?.simulated && !preview.destructive ? el("p.ok", "Simulated: nothing is overwritten.") : null,
    card.tainted ? el("p.warn", "Asked for after reading untrusted content.") : null,
    card.critic_note
      ? el(card.critic_sound ? "p.ok" : "p.bad", `Second opinion: ${card.critic_note}`)
      : null,
    el("pre", args),
    preview?.detail ? el("pre", preview.detail) : null,
    card.reason ? el("p.muted", card.reason) : null,
    buttons,
  );

  node.settle = (text) => {
    if (buttons.isConnected || buttons.parentNode) buttons.replaceWith(el("p.outcome", text));
  };
  const answer = async (approved, scope, text) => {
    node.answering = true; // the turn can move on before this reply arrives
    for (const b of buttons.children) b.disabled = true;
    const counted = await guarded(() => wire.decide(card.approval_id, approved, scope));
    if (counted === undefined) {
      node.answering = false;
      for (const b of buttons.children) b.disabled = false;
      return;
    }
    const outcome = counted ? text : "Too late: already decided on another device, or expired.";
    node.settle(outcome);
    $("announce").textContent = outcome;
    onDone();
  };
  buttons.append(
    el("button", { type: "button", onclick: () => answer(false, "once", "Denied.") }, "Deny"),
    el("button", { type: "button", onclick: () => answer(true, "once", "Approved once.") }, "Approve once"),
    el("button", { type: "button", onclick: () => answer(true, "session", "Approved for this session.") }, "Approve for this session"),
  );
  return node;
}

const waiting = new Map(); // approval id -> its card in the Approvals view

async function pollApprovals() {
  if (document.hidden || !$("pair").hidden) return;
  const cards = await guarded(wire.approvals);
  if (!cards) return;
  const live = new Set(cards.map((c) => c.approval_id));
  for (const [id, node] of waiting) {
    if (!live.has(id)) {
      node.remove();
      waiting.delete(id);
    }
  }
  let fresh = null;
  for (const card of cards) {
    if (waiting.has(card.approval_id)) continue;
    fresh = card;
    const node = approvalCard(card, pollApprovals);
    waiting.set(card.approval_id, node);
    $("approval-list").append(node);
  }
  $("approvals-empty").hidden = cards.length > 0;
  $("count").hidden = cards.length === 0;
  $("count").textContent = cards.length;
  document.title = cards.length ? `(${cards.length}) Mikey` : "Mikey";
  if (fresh) $("announce").textContent = `${fresh.tool} is waiting for your approval.`;
}

const shown = new Map(); // nudge id -> its notice

/** Reminders and meetings. They stay until "Done", here or wherever else they were heard. */
async function pollReminders() {
  if (document.hidden || !$("pair").hidden) return;
  const due = (await guarded(wire.nudges))?.filter((n) => n.kind === "reminder" || n.kind === "calendar");
  if (!due) return;
  const live = new Set(due.map((n) => n.id));
  for (const [id, node] of shown) {
    if (!live.has(id)) {
      node.remove();
      shown.delete(id);
    }
  }
  for (const n of due) {
    if (shown.has(n.id)) continue;
    const done = async () => {
      await guarded(() => wire.heard(n.id));
      pollReminders();
    };
    const node = el("div.notice.bar", el("p", n.text), el("button", { type: "button", onclick: done }, "Done"));
    shown.set(n.id, node);
    $("reminders").append(node);
  }
}

// --- chat ---

// randomUUID needs HTTPS, which a page on your own network does not have.
const newSession = () => `web-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
let session = newSession();
let running = null; // AbortController of the turn in progress

function say(node) {
  const log = $("log");
  const follow = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
  $("log-empty").hidden = true;
  log.append(node);
  if (follow) log.scrollTop = log.scrollHeight;
  return node;
}

/** What to know before believing a reply. "Could not be checked" is never a pass. */
function answerMarks(ev, state) {
  const marks = [];
  if (ev.tainted) marks.push(el("li.warn", "Drew on untrusted content"));
  if ("verified" in ev) {
    marks.push(
      ev.verified === true ? el("li.ok", "Checked independently")
        : ev.verified === false ? el("li.bad", "Failed an independent check")
          : el("li.warn", "Could not be checked"),
    );
  }
  if (ev.tier === "T0") marks.push(el("li", "Private, kept on this machine"));
  const local = ev.served_by === "ollama";
  if (ev.served_by && ev.served_by !== state.provider) {
    marks.push(el(local ? "li.warn" : "li", `${state.provider} was unavailable, answered by ${local ? "the weaker local model" : ev.served_by}`));
  } else if (ev.served_by) {
    marks.push(el("li", local ? "Local model" : ev.served_by));
  }
  if (state.brain === "reflex") marks.push(el("li", "Instant, no model"));
  else if (state.brain && state.brain !== "operator") marks.push(el("li", `${state.brain} brain`));
  return el("ul.marks", ...marks);
}

/** The card is answered, here or elsewhere, once the turn moves on. */
function settleCard(state) {
  if (!state.card?.answering) state.card?.settle("Already decided, or expired.");
  state.card = null;
}

// One renderer per StreamEvent kind. tests/test_web.py fails if the gateway can
// send a kind that is missing here.
const RENDER = {
  status(ev, state) {
    Object.assign(state, { provider: ev.provider, brain: ev.brain, turn: ev.turn_id });
  },
  action(ev) {
    say(el("p.step", `${ev.tool} ${JSON.stringify(ev.args ?? {}).slice(0, 160)}`));
  },
  approval_request(ev, state) {
    state.card = say(approvalCard(ev, pollApprovals));
    pollApprovals();
  },
  action_result(ev) {
    say(el(ev.ok ? "p.step" : "p.step.bad", `${ev.tool ?? "Step"}: ${ev.ok ? "done" : "failed"}`));
  },
  final(ev, state) {
    const why = el("button.link", { type: "button", onclick: () => openTrace(ev.turn_id) }, "Why this answer?");
    say(el("article.reply", answerMarks(ev, state), el("p.text", ev.text), why));
  },
  error(ev) {
    say(el("p.bad", ev.message));
  },
};

async function runTurn(text) {
  running = new AbortController();
  const state = { provider: "" };
  say(el("article.asked", el("p.text", text)));
  const busy = say(el("p.muted", "Working…"));
  $("send").textContent = "Stop";
  let finished = false;
  const stop = running;
  try {
    await guarded(async () => {
      try {
        for await (const ev of wire.turn(session, text, stop.signal)) {
          if (ev.kind !== "approval_request") settleCard(state);
          RENDER[ev.kind]?.(ev, state);
          finished ||= ev.kind === "final" || ev.kind === "error";
          if (!finished) say(busy);
        }
      } catch (err) {
        if (err.name !== "AbortError") throw err;
      }
    });
  } finally {
    busy.remove();
    settleCard(state);
    if (!finished) {
      // Not resent automatically: some of its actions may already have run.
      const note = say(el("p.warn", stop.signal.aborted ? "Stopped. " : "Interrupted before it finished. "));
      if (state.turn) note.append(el("button.link", { type: "button", onclick: () => openTrace(state.turn) }, "See what already ran"));
    }
    running = null;
    $("send").textContent = "Send";
  }
}

$("composer").addEventListener("submit", (e) => {
  e.preventDefault();
  if (running) return running.abort();
  const text = $("input").value.trim();
  if (!text) return;
  $("input").value = "";
  resize();
  $("log").scrollTop = $("log").scrollHeight;
  runTurn(text);
});

function resize() {
  $("input").style.height = "auto";
  $("input").style.height = `${Math.min($("input").scrollHeight + 2, 200)}px`;
}
$("input").addEventListener("input", resize);
$("input").addEventListener("keydown", (e) => {
  // On a phone Enter is the only way to start a new line.
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && matchMedia("(pointer: fine)").matches) {
    e.preventDefault();
    if (!running) $("composer").requestSubmit();
  }
});

$("new-chat").addEventListener("click", () => {
  running?.abort();
  session = newSession();
  $("log").replaceChildren($("log-empty"));
  $("log-empty").hidden = false;
  $("input").focus();
});

// --- memory ---

const from = (h) => {
  const [kind, type, ...name] = h.source.split(":");
  const source = { user: "you", agent: "Mikey's notes" }[h.source]
    ?? (kind === "connector" ? `${type} ${name.join(":")}` : kind === "web" ? "the web" : h.source);
  return `From ${source}, ${when(h.ts)}`;
};

function hitCard(h) {
  const slot = el("div.actions");
  const node = el(
    "article.card",
    el("p.text", h.text.length > 600 ? `${h.text.slice(0, 600)}…` : h.text),
    el("p.muted", from(h)),
    h.trusted ? null : el("p.warn", "Untrusted: may contain text someone else wrote."),
    slot,
  );
  const idle = () =>
    slot.replaceChildren(el("button", { type: "button", onclick: ask }, "Forget"));
  const ask = () => {
    const keep = el("button", { type: "button", onclick: () => { idle(); slot.firstChild.focus(); } }, "Keep");
    slot.replaceChildren(
      el("span", "Forget this for good?"),
      keep,
      el("button.danger", { type: "button", onclick: drop }, "Forget it"),
    );
    keep.focus();
  };
  const drop = async () => {
    const report = await guarded(() => wire.forget(h.event_id));
    if (report) node.replaceChildren(report.verified ? el("p.ok", "Forgotten, and confirmed gone.") : el("p.bad", "Could not confirm it is gone."));
  };
  idle();
  return node;
}

$("recall").addEventListener("submit", async (e) => {
  e.preventDefault();
  const q = $("q").value.trim();
  if (!q) return;
  const hits = await guarded(() => wire.recall(q));
  if (hits) $("hits").replaceChildren(...(hits.length ? hits.map(hitCard) : [el("p.muted", `Nothing in memory matches “${q}”.`)]));
});

const nameButton = (name, count) =>
  el("li", el("button.link", { type: "button", onclick: () => openName(name) }, name), el("span.muted", ` ${count}`));

async function loadNames() {
  const list = await guarded(wire.entities);
  if (!list) return;
  $("graph").replaceChildren(
    list.length
      ? el("ul.names", ...list.map((e) => nameButton(e.entity, e.memories)))
      : el("p.muted", "No names yet. They appear as you talk to Mikey and add documents."),
  );
}

async function openName(name) {
  const r = await guarded(() => wire.related(name));
  if (!r) return;
  const back = el("button", { type: "button", onclick: loadNames }, "All names");
  $("graph").replaceChildren(
    el("div.bar", el("h3", r.entity), back),
    el("p.muted", `In ${r.memories} ${r.memories === 1 ? "memory" : "memories"}. The number is how many of them mention both.`),
    r.related.length
      ? el("ul.names", ...r.related.map((e) => {
          const item = nameButton(e.entity, e.weight);
          if (!e.trusted) item.append(el("span.warn", " untrusted source"));
          return item;
        }))
      : el("p.muted", "Nothing else appears alongside it."),
  );
  back.focus();
}

// --- traces ---

// A turn id is a ULID: its first ten characters are the time it was made.
const ulidTime = (id) =>
  [...id.slice(0, 10)].reduce((t, c) => t * 32 + "0123456789ABCDEFGHJKMNPQRSTVWXYZ".indexOf(c), 0);

function traceItem(id, open = false) {
  const body = el("div");
  const item = el("details.card", { open }, el("summary", when(ulidTime(id)), " ", el("code", id)), body);
  const load = async () => {
    if (!item.open || body.childNodes.length) return;
    const spans = await guarded(() => wire.trace(id));
    if (spans) body.replaceChildren(...spans.map((s) => el("div.span", el("h3", s.kind.replaceAll("_", " ")), el("pre", JSON.stringify(s.payload, null, 2)))));
  };
  item.addEventListener("toggle", load);
  if (open) load();
  return item;
}

let wanted = null; // the turn "Why this answer?" asked for

async function loadTraces() {
  const open = wanted;
  wanted = null;
  const ids = await guarded(wire.turns);
  if (!ids) return;
  if (open && !ids.includes(open)) ids.unshift(open);
  $("trace-list").replaceChildren(...(ids.length ? ids.map((id) => traceItem(id, id === open)) : [el("p.muted", "No turns yet.")]));
}

function openTrace(id) {
  wanted = id;
  location.hash = "traces";
}

// --- status ---

const row = (name, value, state = "") => [el("dt", name), el(state ? `dd.${state}` : "dd", String(value))];

async function loadStatus() {
  const [h, open, b] = await Promise.all([guarded(wire.health), guarded(wire.missions), guarded(wire.brief)]);
  if (!h || !h.authenticated) return;
  const rows = [
    ...row("Answering", `${h.provider}${h.model ? `, ${h.model}` : ""}`),
    ...row("If that fails", h.fallback || "nothing to fall back on", h.fallback ? "" : "muted"),
    ...row("Audit trail", h.audit_chain_valid ? "Intact" : "Broken: entries were changed or removed", h.audit_chain_valid ? "ok" : "bad"),
    ...row("Reachable from", h.bound_wide ? "your network" : "this computer only"),
    ...row("Spent this month", `$${h.spend.total_usd.toFixed(2)} of $${h.spend.budget_usd}`, h.spend.over_budget ? "bad" : h.spend.warning ? "warn" : ""),
  ];
  for (const p of h.today.providers) {
    const used = p.metered_by === "calls" ? `${p.calls} of ${p.call_cap} requests` : p.cap ? `${p.tokens.toLocaleString()} of ${p.cap.toLocaleString()} tokens` : `${p.tokens.toLocaleString()} tokens`;
    rows.push(...row(`${p.provider} today`, p.exhausted ? `${used}, used up` : used, p.exhausted ? "bad" : p.warning ? "warn" : ""));
  }
  for (const [p, until] of Object.entries(h.sidelined)) rows.push(...row("Stood down", `${p}, until ${when(until)}`, "warn"));
  $("status-body").replaceChildren(
    el("dl", ...rows),
    el("h2", "Unfinished missions"),
    ...(open?.length
      ? open.map((m) => el("article.card", el("p", m.goal), el(m.status === "failed" ? "p.bad" : "p.muted", `${m.status}, step ${m.next_step} of ${m.steps} done`)))
      : [el("p.muted", "None.")]),
    el("h2", "Last 24 hours"),
    ...(b?.lines?.length ? b.lines.map((l) => el("p", l)) : [el("p.muted", "Nothing to report.")]),
  );
}

// --- navigation ---

const LOAD = { approvals: pollApprovals, memory: loadNames, traces: loadTraces, status: loadStatus };

function show(view) {
  for (const id of [...VIEWS, "pair"]) $(id).hidden = id !== view;
  $("nav").hidden = view === "pair";
  for (const a of $("nav").querySelectorAll("a")) {
    if (a.hash === `#${view}`) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
}

function route() {
  if (wire.takeToken(location.hash)) history.replaceState(null, "", "/#chat");
  const name = location.hash.slice(1);
  if (name === "main-content") return $("main-content").focus();
  const view = VIEWS.includes(name) ? name : "chat";
  notice("");
  show(view);
  LOAD[view]?.();
}

$("pair-form").addEventListener("submit", (e) => {
  e.preventDefault();
  if (!wire.takeToken($("link").value)) return notice("That is not a pairing link. It should contain #t= followed by a long code.");
  $("link").value = "";
  location.hash = "chat";
  route();
  pollApprovals();
});

addEventListener("hashchange", route);
function poll() {
  pollApprovals();
  pollReminders();
}
document.addEventListener("visibilitychange", poll);
route();
poll();
setInterval(poll, POLL_MS);
