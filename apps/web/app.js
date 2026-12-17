// Renders what wire.js yields. All text goes in through textContent: replies,
// previews and memories can contain text written by strangers.

import { HERE, LISTENER, ears } from "./ears.js";
import { answer, follow } from "./answer.js";
import { reactor } from "./reactor.js";
import * as wire from "./wire.js";

const $ = (id) => document.getElementById(id);
const VIEWS = ["chat", "voice", "approvals", "memory", "traces", "status"];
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
    card.tainted ? el("p.warn", "Asked for after reading a web page or a file.") : null,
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

// --- push: told about a card even with this page closed ---

// Push needs HTTPS (tailscale serve) and, on an iPhone, the page added to the home screen.
const pushable = "serviceWorker" in navigator && "PushManager" in window && isSecureContext;

/** The push worker, once active. Not serviceWorker.ready: that waits for a worker
 *  controlling this page, and one scoped to /app/ never controls "/". */
async function pushWorker() {
  const reg = await navigator.serviceWorker.register("/app/sw.js");
  const pending = reg.installing ?? reg.waiting;
  if (pending) {
    await new Promise((done) => pending.addEventListener("statechange", () => pending.state === "activated" && done()));
  }
  return reg;
}

/** Offer the button, or quietly re-send a subscription the gateway may have lost. */
async function pushState() {
  if (!pushable || !$("pair").hidden) return;
  const reg = await pushWorker();
  const sub = await reg.pushManager.getSubscription();
  const on = Boolean(sub) && Notification.permission === "granted";
  $("push").hidden = on;
  if (on) await guarded(() => wire.subscribe(sub.toJSON()));
}

async function enablePush() {
  if ((await Notification.requestPermission()) !== "granted") {
    return notice("Notifications are blocked for this page. Allow them in the browser's site settings first.");
  }
  const key = await guarded(wire.pushKey);
  if (!key) return;
  const raw = Uint8Array.from(atob(key.replaceAll("-", "+").replaceAll("_", "/")), (c) => c.charCodeAt(0));
  try {
    const reg = await pushWorker();
    const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: raw });
    if (await guarded(() => wire.subscribe(sub.toJSON()))) {
      $("push").hidden = true;
      notice("Done. This device will be told when an approval is waiting.");
    }
  } catch (err) {
    notice(`This browser would not turn on notifications: ${err.message}`);
  }
}
$("push").addEventListener("click", enablePush);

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
  if (ev.tainted) marks.push(el("li.muted", "Used text from the web, a file or an app"));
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
const phoneLink = ({ name, url }) => el("a", { href: url }, `Open ${name}`);

/** Open what Mikey opened on this phone. The link stays on screen in case iOS wanted a tap. */
function openOnPhone(ev) {
  location.href = ev.url;
  return phoneLink(ev);
}

const SURFACE = HERE ? "" : /Android/.test(navigator.userAgent) ? "android" : "phone";

const RENDER = {
  phone_open(ev, state) {
    // An iPhone opens one app per answer; the rest stay as links to tap.
    say(el("p", state.opened ? phoneLink(ev) : openOnPhone(ev)));
    state.opened = true;
  },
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
        for await (const ev of wire.turn(session, text, stop.signal, "", SURFACE)) {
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
$("input").addEventListener("focus", () => wire.ready());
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
    h.trusted ? null : el("p.warn", "May contain text someone else wrote."),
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
          if (!e.trusted) item.append(el("span.warn", " from outside"));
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

// --- voice ---

const VOICE = {
  off: "Voice is off",
  asleep: HERE ? "Say “hey Mikey”" : "Tap Talk, then speak",
  listening: HERE ? "Listening" : "Listening. Tap Done when you’ve finished",
  hearing: "Making out what you said",
  thinking: "Thinking",
  speaking: "Speaking",
};
const PRESS = { asleep: ["talk", "Talk"], speaking: ["stop", "Stop"], ...(HERE ? {} : { listening: ["done", "Done"] }) };
const LISTEN_MS = 100;

const put = (id, text) => $(id).textContent !== text && ($(id).textContent = text);
const toolName = (tool) => tool.replace(/^mcp__/, "").replaceAll(/_+/g, " ");

/** An answer as written, with its links as names, and the sources it listed apart. */
function readAnswer(text) {
  const [, body, listed] = /^([\s\S]*?)(?:\n+\W*Sources?\W*:([\s\S]*))?$/i.exec(text);
  const found = (part) => [...part.matchAll(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)|(https?:\/\/[^\s)\]>"]+)/g)]
    .map(([, name, named, bare]) => ({ name, url: named ?? bare }));
  const sources = new Map([...found(body), ...found(listed ?? "")].filter((s) => URL.canParse(s.url)).map((s) => [s.url, s]));
  return {
    body: body.replace(/\[([^\]]+)\]\(https?:\/\/[^)\s]+\)/g, "$1").replace(/\*\*(.+?)\*\*/g, "$1").trim(),
    sources: [...sources.values()],
  };
}

function sourceLink({ name, url }) {
  const host = new URL(url).hostname.replace(/^www\./, "");
  const link = el("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, name && name !== url ? name : host);
  return el("li", link, name && name !== url ? el("span.muted", host) : null);
}

/** The exchange on screen: what it did, where that came from, what to know first. */
function turnDetail(turn) {
  const { sources } = readAnswer(turn.said);
  const steps = turn.steps.map((s) =>
    el("li", toolName(s.tool), s.ok === null ? el("span.muted", "working") : s.ok ? el("span.ok", "done") : el("span.bad", "failed")));
  const answer = turn.answer;
  return [
    turn.opened ? el("section", el("h2", "Opened"), el("ul.rows.links", ...turn.opened.map((o) => el("li", phoneLink(o))))) : null,
    steps.length ? el("section", el("h2", "What it did"), el("ul.rows", ...steps)) : null,
    sources.length ? el("section", el("h2", "Sources"), el("ul.rows.links", ...sources.map(sourceLink))) : null,
    answer
      ? el("section", el("h2", "About this answer"), answerMarks(answer, { provider: answer.served_by }),
          answer.turn_id ? el("button.link", { type: "button", onclick: () => openTrace(answer.turn_id) }, "Why this answer?") : null)
      : null,
  ];
}

let provider = "";
const TRY = ["what's on my calendar today?", "remind me to call home at six", "open Spotify", "set the volume to 30"];

function showTurns(turns) {
  const current = turns.at(-1);
  const earlier = turns.slice(0, -1).reverse();
  const said = current ? readAnswer(current.said).body : "";
  put("voice-heard", current?.heard ?? "");
  answer($("voice-said"), said);
  const long = said.length > 110;
  $("voice-said").classList.toggle("long", long);
  $("voice-said").tabIndex = long ? 0 : -1; // so the arrow keys can scroll it
  $("voice-turns").replaceChildren(
    ...[
      ...(current ? turnDetail(current) : []),
      earlier.length
        ? el("section", el("h2", "Earlier"), el("ul.earlier", ...earlier.map((t) =>
            el("li", t.heard ? el("p", t.heard) : null, el("p.muted", readAnswer(t.said).body || "No answer")))))
        : null,
      turns.some((t) => t.heard)
        ? null
        : el("section", el("h2", "Things to ask"), el("ul.earlier", ...[...TRY, provider === "claude" ? "what happened in AI this week?" : null]
            .filter(Boolean).map((t) => el("li", t)))),
    ].filter(Boolean),
  );
}

let liveAt = 0; // when what is being said was last put on screen
const hearing = ears({
  heard: (text) => guarded(() => wire.said(text)),
  live: (text) => {
    if (!text) return;
    put("voice-heard", "");
    answer($("voice-said"), text);
    $("voice-said").classList.remove("long");
    liveAt = Date.now();
  },
  stop: () => guarded(() => wire.press("stop")),
  trouble: (why) => {
    notice(why === "refused"
      ? "This page was not allowed to use the microphone, so this computer is doing the hearing. To change that, click the icon left of the address and allow it."
      : `${LISTENER}'s speech recognition can't be reached, so this computer is doing the hearing.`);
    loadNow();
  },
});

// Only one tab listens, or everything would be heard twice: the one looked at last.
let mine = false;
function claimEars() {
  if (mine || !hearing.able) return;
  mine = true;
  navigator.locks.request("mikey-ears", { steal: true }, () => new Promise(() => {})).catch(() => { mine = false; });
}
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !$("voice").hidden) claimEars();
});

let light; // the reactor, once the view has been opened. null: no WebGL here
let shownTurns = "";

function showVoice(now) {
  const view = $("voice");
  const card = waiting.size > 0 && now.state !== "off";
  if (view.dataset.state !== now.state) view.dataset.state = now.state;
  light?.set(now.state, now.level);
  put("voice-state", card && now.state === "thinking" ? "Needs your approval" : VOICE[now.state]);
  $("voice-press").disabled = !(now.state in PRESS);
  $("voice-press").firstChild.textContent = PRESS[now.state]?.[1] ?? "Talk";
  const turns = JSON.stringify(now.turns);
  // Words that came to nothing give way to the last exchange again.
  if (turns !== shownTurns || (liveAt && Date.now() - liveAt > 5000)) {
    liveAt = 0;
    shownTurns = turns;
    showTurns(now.turns);
  }
  if (now.state === "off") answer($("voice-said"), "Run mikey jarvis on your computer to start it");
}

// --- voice on the phone: its own microphone and speaker, the computer's Whisper ---

const MAX_TALK_MS = 60_000;
const phoneNow = { state: "asleep", level: 0, turns: [] };
const phoneSession = newSession();
let recorder = null;
const voiceOut = new Audio();
// A tenth of a second of silence: an iPhone lets a page play sound later only if it played some during a tap.
const SILENCE = "data:audio/wav;base64,UklGRigAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQQAAACAgICA";
let openAfter = null; // the app to open once the answer has been said
/** Speaking is over: open the app it promised. Opening it earlier would leave the page mid-sentence. */
const spoke = () => {
  if (phoneNow.state === "speaking") phoneNow.state = "asleep";
  const url = openAfter;
  openAfter = null;
  if (url) location.href = url;
};
voiceOut.onended = voiceOut.onerror = spoke;
voiceOut.onplaying = () => phoneNow.state === "speaking" && follow($("voice-said"), voiceOut.duration * 1000);

/** The answer in the computer's voice, so Mikey sounds the same everywhere; the phone's own if that fails. */
async function phoneSay(final) {
  phoneNow.state = "speaking";
  let clip;
  try {
    clip = await wire.say(final);
  } catch {
    clip = null;
  }
  if (phoneNow.state !== "speaking") return; // stopped while it was being made
  if (clip) {
    URL.revokeObjectURL(voiceOut.src);
    voiceOut.src = URL.createObjectURL(clip);
    // A failed or interrupted play ends the answer; switching to the phone's voice midway would be another voice.
    return voiceOut.play().catch(spoke);
  }
  // The computer's voice could not be made at all: the whole answer in the phone's own.
  const other = final.spoken && final.spoken_language && final.spoken_language !== "en";
  const line = new SpeechSynthesisUtterance(other ? final.spoken : readAnswer(final.text).body);
  line.lang = other && final.spoken_language === "hi" ? "hi-IN" : "en-IN";
  line.onend = line.onerror = spoke;
  speechSynthesis.speak(line);
}

async function phoneListen() {
  wire.ready(true);
  voiceOut.src = SILENCE;
  voiceOut.play().catch(() => {});
  speechSynthesis.speak(new SpeechSynthesisUtterance(""));
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch {
    return notice("Mikey was not allowed to use the microphone. Allow it for this page in the phone's settings.");
  }
  const chunks = [];
  const rec = new MediaRecorder(stream);
  rec.ondataavailable = (e) => chunks.push(e.data);
  rec.onstop = () => {
    for (const track of stream.getTracks()) track.stop();
    recorder = null;
    phoneAsk(new Blob(chunks, { type: rec.mimeType }));
  };
  recorder = rec;
  rec.start();
  phoneNow.state = "listening";
  setTimeout(() => rec.state === "recording" && rec.stop(), MAX_TALK_MS);
}

async function phoneAsk(clip) {
  phoneNow.state = "hearing";
  const heard = await guarded(() => wire.hear(clip));
  if (!heard?.text) {
    phoneNow.state = "asleep";
    if (heard) notice("Mikey didn’t catch that. Tap Talk and try again.");
    return;
  }
  const turn = { heard: heard.text, said: "", steps: [], answer: null };
  phoneNow.turns = [...phoneNow.turns.slice(-7), turn];
  phoneNow.state = "thinking";
  let final = null;
  await guarded(async () => {
    for await (const ev of wire.turn(phoneSession, heard.text, undefined, heard.language, SURFACE)) {
      if (ev.kind === "action") turn.steps.push({ tool: ev.tool, ok: null });
      else if (ev.kind === "phone_open") (turn.opened ??= []).push(ev);
      else if (ev.kind === "action_result") {
        const step = turn.steps.findLast((s) => s.tool === ev.tool && s.ok === null);
        if (step) step.ok = ev.ok;
      } else if (ev.kind === "approval_request") pollApprovals();
      else if (ev.kind === "error") turn.said = ev.message;
      else if (ev.kind === "final") final = ev;
    }
  });
  openAfter = turn.opened?.[0]?.url ?? null;
  if (!final) {
    phoneNow.state = "speaking";
    return spoke();
  }
  turn.said = final.text;
  turn.answer = final;
  phoneSay(final);
}

async function pressVoice() {
  const [what] = PRESS[$("voice").dataset.state] ?? [];
  if (!what) return;
  if (HERE) return void (await guarded(() => wire.press(what)));
  if (what === "talk") phoneListen();
  else if (what === "done") recorder?.stop();
  else {
    voiceOut.pause();
    speechSynthesis.cancel();
    phoneNow.state = "speaking";
    spoke(); // stopping the voice still opens what was asked for
  }
}
$("voice-press").addEventListener("click", pressVoice);
$("voice-press").querySelector("kbd").hidden = !HERE; // no Space bar on a phone
addEventListener("keydown", (e) => {
  if (e.key !== " " || e.repeat || $("voice").hidden) return;
  if (e.target.closest("a, button, input, textarea, summary")) return; // it has its own use there
  e.preventDefault();
  pressVoice();
});

$("voice-full").hidden = !document.fullscreenEnabled;
$("voice-full").addEventListener("click", () =>
  document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen());
addEventListener("fullscreenchange", () => put("voice-full", document.fullscreenElement ? "Leave full screen" : "Full screen"));

/** The clock, what is coming up, and who is thinking. */
async function loadNow() {
  const [h, b] = await Promise.all([guarded(wire.health), guarded(wire.brief)]);
  if (!h?.authenticated || !b) return;
  if (provider !== h.provider) {
    provider = h.provider;
    shownTurns = "";
  }
  const at = (n) => (n.all_day ? "All day" : new Date(n.at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }));
  const day = h.today.providers.find((p) => p.provider === h.provider);
  $("voice-now").replaceChildren(
    el("section", el("h2", "Coming up"),
      b.next.length ? el("ul.rows.times", ...b.next.map((n) => el("li", el("span.muted", at(n)), n.text))) : el("p.muted", "Nothing in the next 24 hours")),
    el("section", el("h2", "Running on"), el("dl",
      ...row("Thinking", h.provider === "ollama" ? "This computer" : h.provider === "claude" ? "Your Claude login" : h.provider),
      el("dt", "Hearing"), el("dd", hearing.on ? LISTENER : "This computer",
        hearing.able ? el("button.link", { type: "button", onclick: () => {
          hearing.turn(!hearing.on);
          loadNow();
        } }, hearing.on ? "Keep it here" : `Use ${LISTENER}`) : null),
      ...row("Answers today", day?.calls ?? 0),
      ...row("Audit trail", h.audit_chain_valid ? "Intact" : "Broken", h.audit_chain_valid ? "ok" : "bad"))),
  );
}

/** Follows the voice session for as long as this view is open. */
async function followVoice() {
  const working = (yes) => $("voice").classList.toggle("no-light", !yes);
  if (light === undefined) {
    light = reactor($("reactor"), working);
    working(Boolean(light));
  }
  light?.start();
  let refreshed = 0;
  while (!$("voice").hidden) {
    const date = new Date();
    put("clock", date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }));
    put("date", date.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" }));
    // A tab in the background goes on hearing, but only looks when there is something new.
    const listening = mine && hearing.on;
    const away = document.hidden && listening;
    const now = !HERE ? phoneNow
      : document.hidden && !listening ? null
      : await guarded(() => wire.voice(listening ? hearing.state : "off", away ? $("voice").dataset.state : ""));
    if (now) {
      hearing.follow(mine ? now.state : "off", now.turns.at(-1)?.said);
      showVoice(now);
      if (Date.now() - refreshed > 60_000) {
        refreshed = Date.now();
        loadNow();
      }
    } else if (!document.hidden) {
      showVoice({ state: "off", level: 0, turns: [] }); // the computer went away
    }
    if (now && away) continue; // the answer took its time instead
    await new Promise((r) => setTimeout(r, !now || now.state === "off" ? 1000 : LISTEN_MS));
  }
  light?.stop();
  hearing.follow("off");
  following = false;
}
let following = false;
function loadVoice() {
  if (following) return;
  following = true;
  claimEars();
  followVoice();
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

const LOAD = { voice: loadVoice, approvals: pollApprovals, memory: loadNames, traces: loadTraces, status: loadStatus };

function show(view) {
  for (const id of [...VIEWS, "pair"]) $(id).hidden = id !== view;
  $("nav").hidden = view === "pair";
  document.body.dataset.view = view;
  // The cards that wait are the same ones, so they move to where you are looking.
  $(view === "voice" ? "voice-cards" : "approvals").append($("approval-list"));
  for (const a of $("nav").querySelectorAll("a")) {
    if (a.hash === `#${view}`) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
}

function route() {
  const to = location.hash.endsWith("&voice") ? "/#voice" : "/#chat";
  if (wire.takeToken(location.hash)) history.replaceState(null, "", to);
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
  pushState();
});

addEventListener("hashchange", route);
function poll() {
  pollApprovals();
  pollReminders();
}
document.addEventListener("visibilitychange", poll);
route();
poll();
pushState();
setInterval(poll, POLL_MS);
