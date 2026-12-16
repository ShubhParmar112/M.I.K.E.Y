// The only module that talks to the gateway: the browser twin of apps/surface.py.
// Every view renders what this returns and makes no request of its own.

const KEY = "mikey.token";

export class Unpaired extends Error {}

/** Take a token out of a pairing link. Returns whether there was one. */
export function takeToken(link) {
  const token = /#t=([\w-]+)/.exec(link)?.[1];
  if (token) localStorage.setItem(KEY, token);
  return Boolean(token);
}

async function call(path, options = {}) {
  const token = localStorage.getItem(KEY);
  if (!token) throw new Unpaired();
  const resp = await fetch(path, {
    ...options,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", ...options.headers },
  });
  if (resp.status === 401) {
    // Another tab may have paired again while this request was on its way.
    if (localStorage.getItem(KEY) === token) localStorage.removeItem(KEY);
    throw new Unpaired();
  }
  return resp;
}

async function json(path, options) {
  const resp = await call(path, options);
  if (!resp.ok) throw new Error(`The gateway answered ${resp.status}.`);
  return resp.json();
}

const post = (body) => ({ method: "POST", body: JSON.stringify(body) });
const enc = encodeURIComponent;

export const health = () => json("/v1/health");
export const brief = () => json("/v1/brief");
export const missions = () => json("/v1/missions").then((r) => r.missions);
export const approvals = () => json("/v1/approvals").then((r) => r.approvals);
export const voice = (ears, since = "") => json(`/v1/voice?ears=${ears}&since=${since}`);
export const said = (text) => json("/v1/voice/words", post({ text }));
export const press = (what) => json("/v1/voice/press", post({ what }));
export const nudges = () => json("/v1/nudges").then((r) => r.nudges);
export const heard = (id) => json(`/v1/nudges/${enc(id)}`, post({ outcome: "shown", how: "web" }));
export const recall = (q) => json("/v1/memory/query", post({ q, k: 10 })).then((r) => r.hits);
export const forget = (id) => json("/v1/memory/forget", post({ event_id: id }));
export const entities = () => json("/v1/graph?limit=30").then((r) => r.entities);
export const related = (name) => json(`/v1/graph?entity=${enc(name)}`);
export const turns = () => json("/v1/traces?limit=30").then((r) => r.turns);
/** A phone recording as text, worked out on the computer: { text, language }. */
export const hear = (clip) => json("/v1/voice/hear", { method: "POST", body: clip, headers: { "Content-Type": clip.type || "application/octet-stream" } });
/** Somebody is about to ask: the computer starts what is slow to start. Never worth an error. */
export const ready = (voice = false) => call(`/v1/ready?voice=${voice}`, { method: "POST" }).catch(() => {});
/** A finished answer spoken in the computer's own voice, as an audio Blob. */
export async function say(final) {
  const { text, spoken, spoken_language, tier } = final;
  const resp = await call("/v1/voice/say", post({ text, spoken, spoken_language, tier }));
  if (!resp.ok) throw new Error(`The gateway answered ${resp.status}.`);
  return resp.blob();
}
export const pushKey = () => json("/v1/push/key").then((r) => r.key);
export const subscribe = (sub) => json("/v1/push/subscriptions", post(sub));
export const trace = (id) => json(`/v1/traces/${enc(id)}`).then((r) => r.spans);

/** Send a decision. False means it came too late: decided elsewhere, or expired. */
export async function decide(id, approved, scope) {
  const resp = await call(`/v1/approvals/${enc(id)}`, post({ approved, scope }));
  if (resp.status === 404) return false;
  if (!resp.ok) throw new Error(`The gateway answered ${resp.status}.`);
  return true;
}

/** Yield each event of one turn. Aborting the signal cancels the turn on the server. */
export async function* turn(session, input, signal, spoken_language = "", surface = "") {
  const resp = await call("/v1/turns", { ...post({ session_id: session, input, spoken_language, surface }), signal });
  if (!resp.ok) throw new Error(`The gateway answered ${resp.status}.`);
  const reader = resp.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    const frames = buffer.split("\n\n");
    buffer = frames.pop();
    for (const frame of frames) {
      if (frame.startsWith("data: ")) yield JSON.parse(frame.slice(6));
    }
  }
}
