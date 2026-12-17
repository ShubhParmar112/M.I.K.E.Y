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
- **Voice view:** a dark room in both themes (`--canvas` `#050608`), holding one light: a pool around it, a faint wash on the walls, dark corners. On a phone the light and what can be pressed fill the screen, and the lists come after. A button that can do nothing is not there. Awake, the room takes on its colour (`--light`, a 900 ms fade). No cards, only headed lists with a hairline. Left: the time, what is coming up, what it runs on. Right: approvals first, then steps, sources, what to know before believing it, earlier exchanges. The answer (`answer.js`) has a headline: its first sentence, when that is 64 characters or less, at 30 to 44 px, tight and light, and the rest under it at 18 px in a quieter ink (`#c3c9d3`). Past 110 characters it is left-aligned and scrolls in its own space, fading at both edges, never under the buttons or the hint. Where the length of the voice is known (both phones) the words light up with it, from half strength, and a long answer scrolls along until a finger takes over; with reduced motion all of it is lit at once. On a wide screen the ring and the buttons never move, whatever is said; on a phone a long answer makes the ring smaller.
- **Android app** (`apps/android`): the same page, stylesheet, reactor and answer, copied in by `build.py`, over the whole screen with the phone's bars hidden. On its side, the light is on the left and the words beside it. A tap stops him; a drag scrolls. Answering without the computer, it says so above the question. `assets/face.html` says again, for a 2022 WebView, what `style.css` says with `dvh`, `:has` and `color-mix`: change both. While he uses the phone he is the light alone, on a dark disc in the corner. Allow and Deny are drawn by Android, not by the page. The app's own screen (`assets/home.html`, filled in by `MainActivity.java`) is the same dark room: the light, which can be touched to talk; one headline at 38 px, weight 300; what he can reach as hairline rows, where a problem is `--warn` and says what to do; one button, filled only when it is the next thing to do. Not listening, the light is out.
- **Icon:** the blue M (`#8ab4ff`) on near-black (`#0b0c0e`), with no ring and no border, in whatever shape the phone gives its icons: rounded on an iPhone, a circle on the Realme. `apps/web/icon.svg` and `res/drawable/icon_front.xml` are the same drawing: change both. In the status bar it is the M alone.
- **Nav:** text labels. Along the top in the voice view. A count beside Approvals when any are waiting.

## 5. Layout
Sidebar 200 px plus a 760 px column from 800 px up. Below that, a bottom bar with the same six items, and the composer above it. Touch targets at least 44 px.

## 6. Accessibility
AA contrast in both themes. Visible focus ring. New approvals announced politely. State always has words, never colour alone.

## 7. Checklist
375, 768, 1280, 1440; both themes; keyboard through every view; approve and deny; expired token; gateway stopped.
