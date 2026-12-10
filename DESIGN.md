# DESIGN.md: M.I.K.E.Y web client

Source of truth for `apps/web/`. Update it when a token or rule changes.

## 1. Context
- **Audience:** one person, at a desk or on a phone. In the first ten seconds they need to see whether anything is waiting for their approval, and be able to ask something.
- **Stack:** plain HTML, CSS and ES modules served by the gateway. Tokens are custom properties on `:root` in `apps/web/style.css`.
- **Must keep:** approval cards with preview and critic note; the untrusted-content mark; who answered; the three-way check result; quota state; traces.

## 2. Direction
- **References:** Linear (near-black canvas, hairline borders, dense hierarchy), Vercel (strict grid, mono captions).
- **Character:** a calm instrument panel. Colour means state, never decoration.
- **Not:** a hologram, a glow, a chat toy with bubbles and avatars.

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
- **Motion:** 120 ms colour changes only; none with reduced motion.

## 4. Components
- **Approval card:** tool, plain summary, effect line (destructive in `--bad`), arguments, diff, reason, critic note, then Deny, Approve once, Approve for this session. No button is focused by default.
- **Reply:** left-aligned text, no bubble. Its marks sit above the text, in words: untrusted content, checked, could not be checked, failed check, answered by.
- **Nav:** text labels. A count beside Approvals when any are waiting.

## 5. Layout
Sidebar 200 px plus a 760 px column from 800 px up. Below that, a bottom bar with the same five items, and the composer above it. Touch targets at least 44 px.

## 6. Accessibility
AA contrast in both themes. Visible focus ring. New approvals announced politely. State always has words, never colour alone.

## 7. Checklist
375, 768, 1280, 1440; both themes; keyboard through every view; approve and deny; expired token; gateway stopped.
