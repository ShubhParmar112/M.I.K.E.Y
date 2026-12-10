# M.I.K.E.Y — Comparative Positioning

### What the neighbours built, and what is actually ours

**Status:** Survey · no code changes proposed here except §7, which is a shortlist awaiting approval
**Surveyed:** [adewaskar/jarvis](https://github.com/adewaskar/jarvis) @ `main` (7 Nov 2026) · [open-jarvis/OpenJarvis](https://github.com/open-jarvis/OpenJarvis) @ `main` (11 Nov 2026)
**Method:** repository metadata, full recursive file trees, and both READMEs read end to end. Module-size figures below are blob counts from the Git trees, not estimates.
**Relationship to existing docs:** this is an *external* calibration of the thesis argued in [01-architecture-review.md](01-architecture-review.md) → [02-system-architecture.md](02-system-architecture.md) → [04-intelligence-sovereignty.md](04-intelligence-sovereignty.md). It changes none of it. It does identify one real gap (§7.1).

---

## 0. Verdict (read this even if you read nothing else)

Three "JARVIS" projects, three different questions.

| Project | The question it answers | Where the mass of the code is |
|---|---|---|
| `adewaskar/jarvis` | *Can a personal assistant feel alive?* | the interface — 3D scene, voice pipeline, gesture tracking |
| `OpenJarvis` | *Are local models good enough yet, and at what cost per watt?* | the evaluation harness — 319 files of it |
| **M.I.K.E.Y** | *Can you prove what it did, why, and be safe when it is wrong?* | the ledger and the gates — event log, policy, audit chain, verifier |

**They are not competitors.** `adewaskar/jarvis` owns no cognition at all (it rents Claude Code's). OpenJarvis owns no product (it is a substrate you build one on). M.I.K.E.Y is the only one of the three that is simultaneously a complete assistant *and* owns its full stack from event log to voice.

The one place we are genuinely behind is **tool ecosystem** (§7.1), and it is behind for an avoidable reason.

---

## 1. `adewaskar/jarvis` — a face for Claude Code

| | |
|---|---|
| Language · licence | TypeScript · MIT |
| Size | **69 files**, ~10 MB |
| Traction · age | 791 stars · created 2 Aug 2026 |
| Governance | single author |

### 1.1 What it is

A holographic Iron Man interface (React + Vite + Three.js + hand-written GLSL) in a browser tab, plus a Node bridge. The bridge runs `@anthropic-ai/claude-agent-sdk`, which spawns the real `claude` CLI as a child process. Its own README states the architecture plainly: **the brain literally is Claude Code, headless.**

Two processes, one WebSocket on `:8787`. The browser is the face and the voice; the bridge is the brain and the hands.

### 1.2 The consequence, which is the whole story

It owns **none** of the subsystems this project considers load-bearing. No model gateway, no memory store, no retrieval, no tool registry, no persistence, no event log. All of it is borrowed: the capability surface is simply whatever MCP servers already sit in the user's `~/.claude.json` — `exa`, `serper`, `higgsfield`, `android`, `playwright`, `elevenlabs`. Session transcripts are *off* by default (`JARVIS_KEEP_TRANSCRIPTS=1` to keep them). Close the tab and the session is gone.

This is a deliberate and defensible trade, not an oversight. It buys an enormous capability surface for 69 files, and it is why the README can claim *"the only subscription you need is Claude Code"* — no API keys, billed to an existing login, and a low-end laptop only has to draw the interface.

It also means the project has **no answer to the questions [01](01-architecture-review.md) is about**: nothing is the source of truth, nothing is rebuildable, nothing is auditable after the fact.

### 1.3 What it owns, and owns well: presence

The file sizes say where the effort went.

| File | Size | What it does |
|---|---|---|
| `src/lib/hands.ts` | 35 KB | webcam hand tracking |
| `src/lib/voice.ts` | 29 KB | the speech loop |
| `src/lib/tts.ts` | 29 KB | tiered speech synthesis |
| `src/ui/Blades.tsx` | 27 KB | the UI panels |
| `src/lib/vad.ts` | 9 KB | local energy VAD |
| `index.css` | 51 KB | the look |

Notable decisions worth respecting:

- **Detection is local and energy-based** (`vad.ts`), chosen explicitly because it "cannot quietly fail" — and because it is what makes **barge-in** work: speak while it is talking and it stops mid-sentence.
- **Capability tiers resolve themselves at boot.** The browser probes the bridge's `GET /health`, which reports `{ ok, tts, stt }`. ElevenLabs key present → Scribe + ElevenLabs voice; nothing configured → the browser's own `SpeechRecognition` and `speechSynthesis`, guarded by a heartbeat that recovers when Chrome throttles it. There is no flag to set. It auto-upgrades when a key appears.
- **The interface is exposed to the model as MCP tools** (`bridge/ui.mjs`): `ui_theme`, `ui_reactor`, `ui_orbit`, `ui_chrome`, `ui_effect`, `ui_reset`. So *"make it red, hide the systems list, put that render in orbit"* is a spoken command. This is a genuinely good idea and we have no equivalent.
- **Model-authored HUD panels** against a fixed `.hud-*` design system, sanitised browser-side (DOMPurify + class allowlist + strict CSP) before rendering, with remote images proxied **server-side** through SSRF-guarded `/img` and `/media` so the page never beacons the user's IP at a host the model picked.

### 1.4 Its safety model, and why it differs from ours

Default-deny, but **statically, ahead of time**. `decideTool()` in `bridge/policy.mjs` refuses anything effectful — send, tap, delete, install, pay. A `PreToolUse` hook applies it to every call, and the bridge sets `settingSources: []` so filesystem settings and any global `bypassPermissions` cannot override its own gate. File tools reach only `~/.jarvis/workspace`, the temp dir, and `JARVIS_FILE_ROOTS`; credential paths (`~/.ssh`, `~/.claude`, `.env`) stay refused even inside those. Writes are an all-or-nothing `--writes` flag that adds `Bash`, `Write`, `Edit`, `NotebookEdit`.

The reasoning given for going static is one line and it is correct: **"voice is a poor interface for a confirmation dialog."**

That is the *opposite* of our decision, and the disagreement is real. We chose interactive per-action approval cards. He is right about the constraint — which is precisely why `mikey hud` makes approvals keyboard-only (`y`/`s`/`n`, never Enter) and why `mikey voice` keeps the same cards rather than inventing a spoken consent flow. **A spoken "yes" is not an approval**; that is the design constraint his gate concedes to and ours routes around.

### 1.5 One line

Zero-intelligence shell, maximum embodiment. A cloud brain with a beautiful body.

---

## 2. `open-jarvis/OpenJarvis` — a research platform

| | |
|---|---|
| Language · licence | Python + Rust · Apache-2.0 |
| Size | **2,207 files**, ~88 MB |
| Traction · age | 14,402 stars · created 15 Feb 2026 |
| Governance | Stanford Hazy Research + Scaling Intelligence Lab; arXiv [2605.17172](https://arxiv.org/abs/2605.17172), mkdocs site, public leaderboard, Discord, sponsors (Laude Institute, GCP, Lambda, IBM Research, Stanford HAI) |

### 2.1 What it is

Not an assistant — a **framework you build assistants on**. Its README names the ambition directly: *"in the spirit of PyTorch."*

### 2.2 The thesis, which we partly share

From the companion *Intelligence Per Watt* research: local language models already handle **88.7% of single-turn chat and reasoning queries**, and intelligence efficiency improved **5.3× from 2023 to 2025**. Therefore the models and hardware are increasingly ready, and what was missing is the software stack. Local-first by default via Ollama; cloud only when truly necessary.

**That is our premise too** ([04 §0](04-intelligence-sovereignty.md)). We arrived at it from sovereignty and accountability; they arrived at it from energy economics. Same conclusion, different reason — and, as §5 shows, a materially different posture toward the model once you get there.

### 2.3 Where the code actually lives

```
src/openjarvis/evals      319      rust/crates   143
src/openjarvis/learning     83     frontend/src  104
src/openjarvis/agents       73     tests/        742
src/openjarvis/tools        68
src/openjarvis/cli          58
src/openjarvis/connectors   41
src/openjarvis/channels     38
src/openjarvis/skills       38
src/openjarvis/server       26
... recipes, security, telemetry, engine, templates,
    mining, speech, core, operators, analytics, bench,
    mcp, workflow, a2a, daemon, memory, sandbox,
    scheduler, traces, sessions, intelligence, prompt
```

`evals` is the single largest module in the repository — larger than `agents`, `tools` and `cli` combined. **The evaluation harness is the product.** Energy, FLOPs, latency and dollar cost are first-class constraints alongside accuracy, with a public leaderboard to rank against.

Then a **learning loop** on top of it: `jarvis optimize skills --policy dspy` improves skills from local trace history, `jarvis bench skills` measures the delta. Note the ordering — measure first, then improve. That is the same discipline as our own non-negotiable *"measured self-improvement only; no reflection without an evaluation harness."* They simply built 319 files of harness before anything else.

Also shipped: 8 built-in agents across 3 execution modes (on-demand / scheduled / continuous), 5 starter presets, skills importable from the [agentskills.io](https://agentskills.io/specification) open standard (~150 from Hermes, ~13,700 from OpenClaw), a Tauri desktop app, Docker deploys, and packaged `.exe` / `.dmg` / `.deb` / `.rpm` / `.AppImage` installers.

### 2.4 Note the one thing it does *not* have

`memory` is **4 files**. `traces` is 4. `sessions` is 3. For a project whose name promises a personal AI, the lifelong-memory substrate is the thinnest part of the tree — roughly 0.5% of it.

This is the clearest evidence that it is a research platform rather than a personal assistant: it is built to run *experiments* that start fresh and are scored, not to accumulate one person's decade. The thing [01 §1.3](01-architecture-review.md) calls the core research problem of this entire project — precision at recall time — is not where their effort went.

### 2.5 One line

A measurement-driven substrate for local AI, with a lab and a paper behind it.

---

## 3. The axis between the two of them

They are barely in the same category.

| | `adewaskar/jarvis` | `OpenJarvis` |
|---|---|---|
| Kind of thing | a product (one experience) | a platform (a substrate) |
| Where cognition runs | Anthropic's servers | the user's own GPU/CPU |
| Who owns the model layer | nobody — it is Claude Code | OpenJarvis, with a pluggable engine |
| Persistence | none by default | per-agent, thin |
| What is measured | nothing | energy, FLOPs, latency, cost, accuracy |
| Files | 69 | 2,207 |
| Behind it | one author | a Stanford lab and seven sponsors |
| Fails if | your Claude subscription lapses | you wanted a finished assistant |

If #1 is a body without a brain, #2 is a brain-building workshop with no particular body.

---

## 4. Where M.I.K.E.Y sits

M.I.K.E.Y shares **OpenJarvis's premise** (local-first — and further: keyless by default, refusing to read an API key *even when one is exported*) and **adewaskar's scope** (one person's actual working assistant, not a platform) with none of its dependence.

The axis neither project is on is **accountability**. Not "is it fast and cheap" and not "does it feel alive" — *can you prove what it did and why, and can it be wrong safely.*

### 4.1 Six subsystems neither repository has at all

1. **Append-only event log as the single source of truth** — `core/events/`, SQLite WAL, versioned schema. Memory, index and every projection is *derived and rebuildable*; `mikey reindex` throws them away and regenerates from the log. OpenJarvis has a `traces/` module for learning data; `adewaskar/jarvis` has nothing. Neither treats the log as ontologically primary, which means neither gets the retroactive-improvement property argued in [01 §1.2](01-architecture-review.md).

2. **Hash-chained audit** of every policy decision, verified by `mikey backup` / `restore`. Tamper-evident history. Neither has an audit chain in any form.

3. **Taint as a first-class data property.** Web content, ingested files and recalled untrusted memories can never authorize an action, and the taint travels with the data through the turn. `adewaskar/jarvis` sanitises model-authored HTML and guards SSRF — real defences, genuinely well done — but at the **I/O edge**, not as a property the data carries. OpenJarvis has a `security/` module (20 files) but no equivalent provenance rule.

4. **Interactive per-action approval with simulate-first previews** — diff, dry-run, or the literal memory text, for destructive operations. See §1.4 for why this is a live disagreement rather than a straight win.

5. **Durable missions** — multi-step, policy-gated per step, resumable after a reboot with approval state persisted. OpenJarvis has `scheduler/` and continuous agents; it does not have crash-resumable plans whose consent state survives with them.

6. **Reach as a human-only act.** `mikey project add` is the only way to open a directory outside the sandbox, and **there is no tool for it** — the model cannot widen its own blast radius. `adewaskar/jarvis` has the same instinct as an env var (`JARVIS_FILE_ROOTS`); ours is enforced state in the log, which means it is also auditable.

### 4.2 And the cluster that is unusual anywhere

Engineering for the *specific ways weak local models fail*:

- A **brain fleet** that is capability profiles — prompt + tool allowlist — not separate models, with an always-local heuristic router.
- The `reasoning` brain holds **no tools**, so a lookup cannot be substituted for the algebra.
- A separate `verifier` brain that re-derives from the original problem and is **not shown** the first brain's working.
- **Three-valued verification** — confirmed / checked-and-found-wanting / **could not be checked** — because a verifier that is down, or too weak to return a verdict, must never read as a clean bill of health. A weak local model verifying itself is the case this guards against, and it is the normal case on this hardware.
- A **deterministic arithmetic auditor** (`core/models/arithmetic.py`) that catches `0.92 × 34,240 = 17,940` instantly, for free, and just as reliably on a 3B as on a 70B — and skips symbolic claims so it never cries wolf.
- **Degeneration detection**: repetition collapse, restart-after-answer, and the dangerous one — the *asserted answer*, where the reply retracts its own working and then announces a result it never computed. That one can be **right**, recalled from training data rather than derived, and only falls apart when you ask how it got there.

### 4.3 Two more that are ours alone

**Quota governance as a designed subsystem.** Monthly dollar budget enforced at the model gateway — the same single door as the Tier-0 privacy rule — plus a per-day free-tier token gauge, provider stand-down on a 429 for the duration the provider itself named, and a chat banner that distinguishes *cloud exhausted* from *cloud offline* because those mean very different things about how much to trust the next answer. The whole subsystem rests on one correct insight: **silently dropping onto a 3B model is worse than an error.** Neither repository models quota at all.

**Bilingual on-device voice** — English and Hindi, spoken replies following the language used, with Tier-0 content never handed to a cloud voice. Neither repository attempts a second language.

---

## 5. The philosophical split from OpenJarvis

Worth stating sharply, because it is the one real disagreement between two projects that share a premise:

> **OpenJarvis measures whether local models are good enough.
> M.I.K.E.Y assumes they frequently are not, and builds guardrails for their known failure signatures.**

Both are local-first. One treats model quality as a *quantity to be benchmarked and improved* — hence 319 files of evals, a leaderboard, and a DSPy optimisation loop. The other treats it as a *hazard to be contained* — hence the no-tools reasoning brain, the independent verifier, three-valued verdicts, the arithmetic auditor and the degeneration screens.

Neither posture is wrong, and they are complementary rather than exclusive: their 88.7% figure is exactly the argument for localizing, and our screens are exactly what you need for the residual 11.3% when the answer still has to ship. The honest asymmetry is that **they can prove their claim and we cannot yet prove ours** — `mikey reasoning-eval` against a golden set is two evals, not a harness, and `--against ollama` shadow comparison is the right shape but a thin sample. [04 §S3](04-intelligence-sovereignty.md) already treats this as the gate before localizing a reasoning brain; this survey raises its priority.

---

## 6. Honest scorecard

| | `adewaskar/jarvis` | `OpenJarvis` | **M.I.K.E.Y** |
|---|---|---|---|
| Event log as source of truth | — | — | **✅** |
| Hash-chained audit | — | — | **✅** |
| Taint / provenance rule | edge sanitisation only | — | **✅** |
| Per-action approval + previews | static gate (deliberate) | — | **✅** |
| Durable, resumable missions | — | scheduled agents | **✅** |
| Verification / degeneration screens | — | — | **✅** |
| Quota + budget governance | — | — | **✅** |
| Multilingual voice | — | — | **✅ (en/hi)** |
| Lifelong memory + retrieval | — | thin (4 files) | **✅** |
| Local-first cognition | ✗ cloud-only | ✅ | **✅ keyless** |
| GUI / embodiment | **✅ 3D, gesture, barge-in** | ✅ Tauri + web GUI | CLI + TUI only |
| MCP support | **✅ the whole ecosystem** | ✅ `mcp/` module | **— none** |
| Skills ecosystem | all of `~/.claude.json` | **✅ ~13,700** | — none |
| Packaged install | `npm install` | **✅ installers + one-liners** | `uv sync` from source |
| Multi-device sync | n/a | cross-device examples | designed in [02](02-system-architecture.md), not built |
| Benchmarks | 4 test files | **✅ 742 + leaderboard** | 486 tests, 2 internal evals |
| Design corpus / ADRs | — | paper + mkdocs | **✅ 5 docs + ADRs** |
| Contributors | 1 | a lab | 1 |

Neither repository has anything resembling our design trail — vision → review → architecture → roadmap → sovereignty, plus ADRs. Both are code-first; OpenJarvis has a paper, which is a different artifact (a result, not a construction argument).

---

## 7. What to take from this — shortlist, awaiting approval

### 7.1 MCP client support — the one real gap

**No MCP is the gap worth flagging hardest.** It is the difference between a dozen hand-written tools and a thousand, and it costs us **nothing architecturally**: the policy engine, the taint rule and the approval cards sit *in front* of an MCP client exactly as they sit in front of `executor/tools.py`. An MCP server is just another tool source with another provenance label.

`adewaskar/jarvis` got phone control, browser driving, image generation and web search **for free** by being an MCP consumer — in 69 files. We are hand-writing each one.

The caution is real and is the reason this is a proposal rather than a change: an MCP server is third-party code with network reach, so every tool it exposes must enter the registry **untrusted by default**, with its results taint-marked exactly as ingested files are. `adewaskar/jarvis`'s own posture — `JARVIS_MCP_SERVERS` to narrow which servers are passed, account connectors excluded unless explicitly enabled — is the right default and arrives at it from the same reasoning. This wants an ADR before any code.

### 7.2 Worth stealing, smaller

- **A capability-probe endpoint.** His `GET /health` returning `{ ok, tts, stt }`, probed once at boot to pick engines with no flag to set, is cleaner than our env-var matrix. `mikey doctor` already computes the same facts; it could serve them.
- **The interface as tools the model may drive.** `ui_theme` / `ui_reactor` / `ui_effect` is a good idea with a clear analogue: `mikey hud` panels the model can address. Policy-gated and non-destructive, so cheap to gate.
- **Energy and latency as first-class eval axes.** OpenJarvis treats watts and FLOPs as constraints alongside accuracy. Our cost governor already meters dollars and tokens; on-device inference has a real power cost that `mikey spend` is silent about, and the localization decisions in [04](04-intelligence-sovereignty.md) are partly energy decisions made without the number.

### 7.3 Explicitly rejected

- **A static ahead-of-time tool gate** (§1.4). Correct for a voice-only product; wrong for ours. Per-action approval with previews is the point, not an ergonomic cost to be optimised away.
- **Borrowing an agent SDK as the brain.** It is why `adewaskar/jarvis` is 69 files, and it is incompatible with every principle in [01](01-architecture-review.md): nothing is the source of truth, nothing is auditable, nothing survives the tab closing.
- **Becoming a platform.** OpenJarvis is 20× our code and has a lab and seven sponsors behind it. Competing on breadth is unwinnable and uninteresting; [01 §1.1](01-architecture-review.md) already settled the general form of this argument.

---

## 8. The sharpest framing

`adewaskar/jarvis` built the best **interface**, and rents the brain.
OpenJarvis built the best **measurement**, and leaves the product to you.

M.I.K.E.Y is building the best **memory and accountability** — the event log, the audit chain, the taint boundary, the three-valued verifier — for one person, over years, where the model is assumed fallible and the system is designed to catch it.

That is a thesis neither of the other two is pursuing. The metric from [01 §7](01-architecture-review.md) is unchanged and is still the only one that matters: **the number of consecutive actions M.I.K.E.Y takes that are correct, explainable, and reversible.** Nothing in this survey suggests a different target. One item in it (§7.1) suggests we are reaching that target across a needlessly small surface.
