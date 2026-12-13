# M.I.K.E.Y: Build Plan

Covers the areas still open on 2026-12-11: web, phone, knowledge graph, calendar and mail, the golden set, plugin isolation, sync and training. It narrows [06](06-embodiment-and-reach.md) §5 and §6 where those were wrong, and says why.

**Status, 2026-12-11:** phases 1 to 6 are built and tested. What is under "Later" is not. The phone was checked in a phone-sized browser window, not on a real phone over Tailscale.

## Goals and limits

One person, one desktop, one or two phones. Local model by default (llama3.2, 3B). No new runtime dependency, no bundler. Every new surface stays a thin client of the gateway.

## Phase 1: gateway foundations

1. **Pending approvals are listable.** `approval_request` exists only in the stream of the turn that raised it, so a phone cannot see it. `ApprovalRegistry` keeps the card beside its future. `GET /v1/approvals` returns the live ones. A card leaves the list when it is decided, times out, or its turn is cancelled (`try/finally` around the yield and the wait, in both `loop.py` and `missions/runner.py`).
2. **One token per device.** `mikey pair NAME` mints a token and appends `DEVICE_ENROLLED {name, token_hash}`. `mikey devices` lists, `mikey revoke NAME` appends `DEVICE_REVOKED`. Only the SHA-256 is stored; the token is 32 random bytes, so a plain hash is enough. The gateway reads the registry from the log on each request, so a revocation made by the CLI process applies to the next request. A device's audit label is `device:NAME` from the registry, never the header it sends. The master token in `gateway.token` stays for local surfaces.
3. **Same-origin pages.** A page served by the gateway to a phone sends `Origin: http://100.x.y.z:43110`, which is refused today. Accept an origin whose host and port equal the `Host` header, only when that host is an IP literal or ends in `.ts.net`. Other names stay refused because DNS rebinding can point them here.
4. **Taint on the wire.** `final` gains `tainted`; `approval_request` gains `tainted`. CLI and HUD render both, and the verification verdict, which they drop today.

5. **Private data stays private on later turns.** A turn whose history, memories or recalls contain T0 data becomes T0, so a cloud model never sees it.
6. **Only memories can be forgotten.** Forgetting a `DEVICE_REVOKED` event would have given the device its access back.
7. **Missions run in the gateway** (`POST /v1/missions/{id}/run`), not in the CLI process, so their cards reach every surface. A mission cannot run twice at once.
8. **A late answer is refused and said to be late.** Two surfaces can show one card; the first answer counts. The chat prompt and the HUD card check the gateway while they wait and close once another screen has answered.

## Phase 2: web client

`apps/web/`: plain HTML, CSS and ES modules served by the gateway at `/` and `/app/`. No framework and no build step, replacing the TypeScript choice in 06 §5.1. `wire.js` is the only module that makes network calls. Views: Chat, Approvals, Memory, Traces, Status. Static files are public; every data call needs the token. The token arrives in the URL fragment, goes to `localStorage`, and the fragment is removed. All model text is inserted with `textContent`. A strict Content-Security-Policy allows only same-origin scripts.

Dropped from 06: the `ui_*` tools (they spend the tool budget that already costs accuracy), the 3D reactor, and browser speech recognition (Chrome sends that audio to Google, which breaks the rule that audio stays on the device). The wake word in 06 §5.3 already exists.

A test lists every `StreamEvent` kind in the source and fails if `app.js` has no renderer for one.

## Phase 3: phone

The same page at phone width, over Tailscale (`tailscale serve` gives HTTPS). Approvals are polled every 4 seconds while the page is visible. Web Push tells the phone when a card is waiting (`core/gateway/push.py`): the payload is encrypted (RFC 8291) and says only that an approval is waiting, the gateway signs with its own VAPID key, and a revoked device's subscription is skipped. Voice on the phone records with the phone's microphone, sends the clip to `POST /v1/voice/hear`, where the computer's Whisper turns it into text, then runs an ordinary turn and speaks the answer with the phone's own speech synthesis.

## Phase 4: calendar and mail

`.ics`, `.eml` and `.mbox` exports go through the existing `FileIngestor` using the standard library. No account login. Each item is untrusted. Items are keyed by UID or Message-ID: unchanged items are skipped, changed ones replace the old version.

## Phase 5: knowledge graph

One projection table, `graph_mentions(event_id, entity, label)`, filled by a deterministic extractor when a memory is projected. Two entities are related when the same event mentions both, so every edge carries the event ids that prove it. `forget` purges it and counts it in the verification; `reindex` rebuilds it. Surfaces: `GET /v1/graph`, `mikey graph NAME`, the Memory view. It is not used in answering until it beats the golden set.

## Phase 6: golden set to 50 cases

Cases are written before the harness is run, and the score is reported as it comes out. Cases written by an assistant are not a personal set; real misses from daily use should replace them.

Result on 50 cases: hit@1 85%, hit@3 90%, MRR 0.871, no false positives. Four are missed: `spend_after`, `teeth`, `lease_rent`, `router_reset`.

## Later

- **Monthly and yearly calendar repeats.** Daily and weekly ones are followed (`core/proactive/agenda.py`).
- **Encrypted sync.** Still deferred by 06 §6 until a month of phone use shows the desktop must be on.
- **Local training.** The exporter exists. The GPU here is an MX450 with 2 GB, which cannot fine-tune a 3B model.
- **30 days of daily use.** Nobody can build this.
