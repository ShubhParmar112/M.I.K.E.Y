# DESIGN.md: M.I.K.E.Y web client

Source of truth for `apps/web/`. Update it when a token or rule changes.

## 1. Context
- **Audience:** one person, at a desk or on a phone. In the first ten seconds they need to see whether anything is waiting for their approval, and be able to ask something.
- **Stack:** plain HTML, CSS and ES modules served by the gateway. Tokens are custom properties on `:root` in `apps/web/style.css`.
- **Must keep:** approval cards with preview and critic note; the untrusted-content mark; who answered; the three-way check result; quota state; traces.

## 2. Direction
- **References:** Linear (near-black canvas, hairline borders, dense hierarchy), Vercel (strict grid, mono captions).
- **Character:** a calm instrument panel. Colour means state, never decoration.
- **Not:** a chat toy with bubbles and avatars. No glow either, with one exception: the reactor in the voice view, and the light it throws on that room.

## 3. Tokens
| Token | Dark | Light | Use |
|---|---|---|---|
| `--canvas` | `#0b0c0e` | `#fbfbfa` | page |
| `--surface` | `#131519` | `#ffffff` | panels, cards |
| `--raised` | `#1b1e24` | `#f1f1ef` | inputs, code, hover |
| `--hairline` | `#2a2e36` | `#dddcd8` | borders |
| `--control` | `#737b88` | `#85837c` | input borders, 3:1 |
| `--ink` | `#eceef1` | `#17181a` | text |
| `--muted` | `#a2a9b4` | `#5b5e64` | captions, meta |
| `--accent` | `#8ab4ff` | `#1f56c4` | links, primary action, focus |
| `--on-accent` | `#0b0c0e` | `#ffffff` | text on accent |
| `--ok` | `#6fcf97` | `#1d7040` | confirmed |
| `--warn` | `#e8b95c` | `#85590a` | untrusted, unverified, local model |
| `--bad` | `#ff8f8a` | `#b3261e` | destructive, failed |

- **Type:** system sans; system mono for ids, arguments, diffs. 13 / 15 / 18 / 24 px. Body 15/1.55. Titles weight 600, tracking -0.01em.
- **Space:** 4, 8, 12, 16, 24, 32. **Radius:** 8 for cards and controls, nothing else.
- **Motion:** 120 ms colour changes only; none with reduced motion. Exceptions, all in the voice view: the reactor, and an answer rising in over 360 ms (`--ease`). With reduced motion the reactor only redraws the sound.

## 4. Components
- **Approval card:** tool, plain summary, effect line (destructive in `--bad`), arguments, diff, reason, critic note, then Deny, Approve once, Approve for this session. No button is focused by default.
- **Reply:** left-aligned text, no bubble. Its marks sit above the text, in words: untrusted content, checked, could not be checked, failed check, answered by.
- **Reactor** (`reactor.js`): the only thing that glows. An arc reactor seen in 3D, leaning and swaying: ten wound coils in a machined ring, a tube of light inside them, and an atom for a core, whose electrons circle faster the busier it is. Dark metal, copper windings, and one colour of light per state, with a near neighbour of it on the clamps, every other orbit and the outer rings. Two hues at once made it a toy. Around it runs a recording of the last ten seconds of sound, newest at the top, running clockwise: the room while it listens, its own voice while it speaks. Outside that are instruments that each measure something: sixty ticks for the seconds, an arc each for minutes and hours, the battery on the left (the state's own light, red under 20 %), loudness on the right. Between them it is nearly empty: a trace of haze, a few sparks. A thin gold trim runs round the ring. Off and asleep it is an unlit machine: bare metal, no instruments, nothing turning. Woken, the light runs round it clockwise. Deep blue when listening, cyan when speaking, amber with a chasing light when busy. The state is always written under it. Without WebGL it is a plain ring.
- **Voice view:** a dark room in both themes (`--canvas` `#050608`), holding one light: a pool around it, a faint wash on the walls, dark corners. On a phone the light and what can be pressed fill the screen, and the lists come after. A button that can do nothing is not there. Awake, the room takes on its colour (`--light`, a 900 ms fade). No cards, only headed lists with a hairline. Left: the time, what is coming up, what it runs on. Right: approvals first, then steps, sources, what to know before believing it, earlier exchanges. The answer is 26 to 38 px; past 110 characters it is 18 px, left-aligned, and scrolls in its own space with a visible bar, never under the buttons. On a wide screen the ring and the buttons never move, whatever is said; on a phone a long answer makes the ring smaller.
- **Android app** (`apps/android`): the same page, stylesheet and reactor, copied in by `build.py`, over the whole screen with the phone's bars hidden. `assets/face.html` says again, for a 2022 WebView, what `style.css` says with `dvh`, `:has` and `color-mix`: change both. While he uses the phone he is the light alone, on a dark disc in the corner. Allow and Deny are drawn by Android, not by the page.
- **Nav:** text labels. Along the top in the voice view. A count beside Approvals when any are waiting.

## 5. Layout
Sidebar 200 px plus a 760 px column from 800 px up. Below that, a bottom bar with the same six items, and the composer above it. Touch targets at least 44 px.

## 6. Accessibility
AA contrast in both themes. Visible focus ring. New approvals announced politely. State always has words, never colour alone.

## 7. Checklist
375, 768, 1280, 1440; both themes; keyboard through every view; approve and deny; expired token; gateway stopped.
