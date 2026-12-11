// Hearing through the browser's own speech recognition. In Chrome that is Google's: no
// key, and much better than the small model on this computer. It runs only while Mikey is
// awake, so the name itself is still listened for at home. Whenever this is off or comes
// up with nothing, the computer works out what it recorded itself.

const Recognition = window.SpeechRecognition ?? window.webkitSpeechRecognition;
const KEY = "mikey.ears";
// Chrome sometimes goes deaf without saying so.
const DEAF_MS = 15000;
// Just after it spoke, what comes in can still be its own voice.
const ECHO_MS = 1500;
const STOP = /\b(stop|wait|enough|quiet|cancel|shut up|never ?mind|mikey|mickey)\b/i;

// Who does the recognising: Edge has the same thing, from Microsoft.
export const LISTENER = navigator.userAgent.includes("Edg/") ? "Microsoft" : "Google";
const PAUSE_MS = 4000; // after this long, what is said is a new sentence on screen

const words = (text) => text.toLowerCase().match(/[\p{L}\p{N}']+/gu) ?? [];

/** `heard(text)`: a finished piece of speech. `live(text)`: what it sounds like so far.
 *  `stop()`: somebody talked over the answer to end it. `trouble(why)`: it gave up. */
export function ears({ heard, live, stop, trouble }) {
  // A microphone belongs to the computer the session runs on, not to a phone looking at it.
  const here = ["127.0.0.1", "localhost"].includes(location.hostname);
  const able = Boolean(Recognition) && here;
  let on = able && localStorage.getItem(KEY) !== "off";
  let rec = null;
  let state = "off";
  let said = ""; // what Mikey is saying, or said last
  let settled = ""; // this sentence so far, the finished pieces of it
  let part = "";
  let skip = 0; // results before this one were said before it was listening
  let seen = 0;
  let turned = 0; // when it began to listen
  let alive = 0;
  let failures = 0;

  const awake = () => on && state !== "off" && state !== "asleep";

  function result(e) {
    if (Date.now() - alive > PAUSE_MS) settled = "";
    alive = Date.now();
    failures = 0;
    seen = e.results.length;
    let fresh = "";
    part = "";
    for (let i = Math.max(e.resultIndex, skip); i < e.results.length; i++) {
      const text = e.results[i][0].transcript.trim();
      if (e.results[i].isFinal) fresh += ` ${text}`;
      else part += ` ${text}`;
    }
    fresh = fresh.trim();
    part = part.trim();
    if (state === "speaking") {
      const word = STOP.exec(`${fresh} ${part}`)?.[0];
      part = "";
      if (word && !words(said).includes(word.toLowerCase())) stop();
      return;
    }
    if (state !== "listening" && state !== "hearing") return void (part = "");
    const own = new Set(words(said));
    if (Date.now() - turned < ECHO_MS && words(fresh || part).every((w) => own.has(w))) return void (part = "");
    if (fresh) heard(fresh);
    settled = `${settled} ${fresh}`.trim();
    live(`${settled} ${part}`.trim());
  }

  function listen() {
    if (rec || !awake()) return;
    rec = new Recognition();
    rec.continuous = true;
    rec.interimResults = true;
    // shortcut: Indian English only; follow MIKEY_STT_LANG if Hindi is wanted here too.
    rec.lang = "en-IN";
    skip = seen = 0;
    alive = Date.now();
    rec.onresult = result;
    rec.onerror = ({ error }) => {
      if (error === "no-speech" || error === "aborted") return;
      failures++;
      const refused = error === "not-allowed" || error === "service-not-allowed";
      if (!refused && failures < 3) return;
      on = false; // until the page is opened again
      trouble(refused ? "refused" : "unavailable");
    };
    const mine = rec;
    rec.onend = () => {
      if (rec !== mine) return;
      rec = null;
      part = "";
      listen(); // it ends by itself after every silence
    };
    try {
      rec.start();
    } catch {
      rec = null;
    }
  }

  function hush() {
    const old = rec;
    rec = null;
    part = "";
    old?.abort();
  }

  return {
    able,
    get on() { return on; },
    /** What the session should know: "off", "on", or "busy" with half a sentence. */
    get state() { return !rec || !awake() ? "off" : part ? "busy" : "on"; },
    turn(yes) {
      on = yes && able;
      failures = 0;
      localStorage.setItem(KEY, yes ? "on" : "off");
      if (on) listen();
      else hush();
    },
    /** Follow the session: its state, and what it is saying. */
    follow(now, saying) {
      if (saying) said = saying;
      if (now !== state) {
        const was = state;
        state = now;
        if (now === "listening" && was !== "hearing") {
          turned = Date.now();
          skip = seen;
          settled = part = "";
        }
      }
      if (!awake()) return hush();
      if (rec && Date.now() - alive > DEAF_MS) hush();
      listen();
    },
  };
}
