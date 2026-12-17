// How an answer is shown, on every screen: its first sentence large when it is short, the
// rest quietly under it, and while it is spoken the words light up with the voice.

const NOT_AN_END = /(?:^|\s)(?:mr|mrs|ms|dr|st|vs|no|e\.g|i\.e)\.$/i;

/** [first sentence with the space after it, the rest]. The first is "" if too long to be a headline. */
export function lead(text) {
  const m = /^(.{1,64}?[.!?…])(\s+)(?=\S)/.exec(text);
  if (m && !NOT_AN_END.test(m[1])) return [m[0], text.slice(m[0].length)];
  return text.length <= 64 && !text.includes("\n") ? [text, ""] : ["", text];
}

/** Puts it on screen. False if it was there already. */
export function answer(box, text) {
  if (box.textContent === text) return false;
  clearInterval(box.following);
  box.classList.remove("following");
  const words = (part) => part.split(/(\s+)/).filter(Boolean).map((w) => {
    if (!w.trim()) return w;
    const s = document.createElement("span");
    s.className = "w";
    s.textContent = w;
    return s;
  });
  box.replaceChildren(...lead(text).map((part, i) => {
    const p = document.createElement("span");
    p.className = i ? "rest" : "lead";
    p.append(...words(part));
    return p;
  }).filter((p) => p.textContent));
  box.scrollTop = 0;
  return true;
}

/** The voice has begun and takes `ms`. shortcut: timed by the length of the words, not the sound; use word times if the voice ever gives them. */
export function follow(box, ms) {
  clearInterval(box.following);
  const words = [...box.querySelectorAll(".w")];
  if (!(ms > 0 && Number.isFinite(ms)) || matchMedia("(prefers-reduced-motion: reduce)").matches) {
    return box.classList.remove("following");
  }
  const weight = (w) => w.textContent.length + 2 + (/[.!?…:]$/.test(w.textContent) ? 8 : /[,;]$/.test(w.textContent) ? 4 : 0);
  const all = words.reduce((sum, w) => sum + weight(w), 0);
  let sum = 0;
  const at = words.map((w) => { const t = (sum / all) * ms; sum += weight(w); return t; });
  const began = performance.now();
  let next = 0, byHand = false;
  for (const w of words) w.classList.remove("on");
  box.classList.add("following");
  box.addEventListener("pointerdown", () => { byHand = true; }, { once: true }); // whoever scrolls it themselves is left alone
  box.following = setInterval(() => {
    const now = performance.now() - began;
    while (next < words.length && at[next] <= now) words[next++].classList.add("on");
    const w = words[Math.max(0, next - 1)];
    if (w && !byHand && box.scrollHeight > box.clientHeight) {
      const y = w.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop;
      box.scrollTo({ top: y - box.clientHeight * 0.4, behavior: "smooth" });
    }
    if (next >= words.length) clearInterval(box.following);
  }, 90);
}
