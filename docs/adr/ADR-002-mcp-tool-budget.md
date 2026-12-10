# ADR-002: How MCP tools are exposed to the model (the tool-schema budget)

**Status:** Accepted · **Date:** 2026-11-11 · **Scope:** phase E1 of [06-embodiment-and-reach.md](../06-embodiment-and-reach.md). Revisit when a resident schema set exceeds its budget, or when the primary model's context and tool-selection accuracy make residency a non-issue.

**Decides:** D1 of [06 §9](../06-embodiment-and-reach.md).
**Does not decide:** whether to adopt MCP at all — [ADR-001](ADR-001-gen1-tech-stack.md) and [02 §8](../02-system-architecture.md) already did, before any code was written. This ADR is only about *how many schemas the model sees per call*.

---

## Context

[ADR-001](ADR-001-gen1-tech-stack.md) committed to "**MCP as the universal tool/connector protocol** — including internally", and called the plugin manager "MCP client + registry + policy wrapper". That direction is not in question. What was never decided is the thing that turns out to govern the whole design: **tool schemas are re-sent on every model call of every step of every turn**, so the number of tools exposed is a recurring input cost and a recurring accuracy cost.

Measured on the current tree:

| | |
|---|---|
| Native tools (`core/orchestrator/tools.py`) | 12 |
| Serialised | 6,296 chars ≈ **1,575 tokens** |
| README's stated input cost per eval case | ~2,400 tokens |

Tool schemas are already ~65% of the input budget. Extrapolating a modest MCP set (`playwright`, `android`, `exa`, a filesystem server, a calendar server) at 150–250 tools:

| Tools exposed | Tokens/call | Against Groq free tier (12,000 TPM) |
|---|---|---|
| 12 (today) | ~1,600 | fine |
| 60 | ~8,000 | ~1 call/min |
| 200 | ~26,000 | **a single call exceeds the per-minute limit** |

Two distinct failures, and the second is worse:

1. **Cost.** A hard wall, not a slowdown, and it arrives well before "all my plugins".
2. **Accuracy.** Tool-selection quality degrades with option count. An 8B local model handed 200 schemas picks wrong. The project's entire posture ([05 §5](../05-comparative-positioning.md)) is that the local model is a hazard to be contained; handing it 200 options is the opposite of containment.

The codebase already hit a smaller version of this and recorded the answer, in the comment above the `git` tool:

> *One schema per connector rather than one per operation. Nine separate tools would read more clearly but cost roughly nine times as much: every schema is re-sent on every model call of every turn, and the daily free allowance is spent on input tokens long before anything else runs out.*

## Decision drivers

1. **Residency is a budget, not a detail.** Whatever is resident is paid for on every call, forever.
2. **Fewer options is a quality feature on a weak model**, not only a cost saving.
3. **Traces must stay reconstructable.** "Why did you do that?" has to be answerable, which means the toolset available on a given turn must be deterministic and recorded.
4. **The policy table is the boundary** (`core/policy/engine.py`: *"Unknown tools are denied — the allowlist is the boundary, not the model's judgment"*). Whatever shape tools take, policy must be able to key on it at a useful granularity.
5. Precedent exists in-tree and was adopted for exactly this reason (`git`, `github`).

## Options considered

### (a) Server-collapsed schemas — **chosen**
One tool per MCP **server**, with an `action` enum over that server's tools and a shared argument object, generated at connect time.

- 20 servers ≈ 20 schemas ≈ a few thousand tokens, flat in the number of underlying tools.
- Deterministic: the resident set is a pure function of which servers are registered. Traces stay honest.
- Policy keys naturally as `mcp:<server>` + per-action table — the identical two-level structure `git` already uses, for the identical reason (`git status` and `git push` must not share a verdict; neither must `playwright:navigate` and `playwright:click`).
- Reuses the project's own precedent and its stated reasoning.
- **Cost:** servers whose tools have genuinely divergent argument shapes collapse lossily, and the enum's per-action descriptions have to be good or the model picks wrong inside the server.

### (b) Retrieved tools — **chosen as a per-server escape hatch**
Index every MCP tool's name + description in the existing memory vector store; inject only the top-k for the turn.

- Full schema fidelity, minimal residency.
- **Rejected as the default on driver 3:** the available toolset becomes a retrieval result, so it varies per turn and can miss. That is hostile to traces and to the audit story — "it didn't do that because the tool wasn't retrieved" is not an explanation anyone can act on.
- Kept as an opt-in **per server**, for servers whose tools really are heterogeneous, where (a) would be lossy. The retrieval result is recorded in the trace so the turn stays reconstructable.

### (c) Two-stage discovery (`mcp_discover` + `mcp_call`) — rejected
One resident search tool plus one generic dispatch tool.

- Minimal residency, full fidelity.
- **Rejected on driver 4.** A generic `mcp_call(server, tool, args)` is a single policy key covering every possible third-party operation, so the policy engine would have to reason about an action it cannot see at rule-authoring time. That inverts the allowlist: the boundary stops being a table and becomes the model's choice of arguments. Also costs an extra round trip per novel tool, on a budget where round trips are the scarce thing.

### (d) Expose everything — rejected
The measured numbers above. Not viable at 60 tools, let alone 200.

## Decision

1. **Default: (a) server-collapsed schemas.** Each registered MCP server contributes exactly one tool schema, built at connect time by collapsing its `list_tools` response into an `action` enum plus a merged argument object.
2. **Per-server opt-in to (b) retrieved tools**, for heterogeneous servers. The retrieved set is written into the turn's trace.
3. **A hard, visible budget.** `MIKEY_TOOL_SCHEMA_BUDGET` (tokens). `mikey mcp tools` prints the resident schema set **and its token cost**. Registering a server that would breach the budget is refused, naming what would have to be removed. The budget is a number you can see before a turn spends it.
4. **Policy keys as `mcp:<server>`** with an `ACTION_RULES`-style per-action table beneath it. Default **ASK**, never ALLOW. A server manifest may *request* read-only classification; only a human-written rule grants it — a manifest is third-party input, and [02 §3](../02-system-architecture.md)'s taint rule already says third-party input cannot authorize anything, including its own privileges.
5. **MCP results are always tainted.** `ToolResult.tainted` already exists and `loop.py` already escalates auto-allows to ASK on a tainted turn, so the injection defence is existing machinery; this decision only requires the flag be set honestly at the boundary.
6. **MCP tools are available to the `operator` brain only.** Never `memory`, never `critic`/`verifier`, and never `reasoning` — a toolless reasoning brain is what stops a lookup substituting for a derivation ([05 §4.2](../05-comparative-positioning.md)), and one line of brain assignment would undo it.

## Consequences

- Residency is **O(servers)**, not O(tools). "All my major plugins" becomes a question of how many servers, which is a number a person can hold in their head and see printed.
- Each server needs a generated enum with usable per-action descriptions. Generation quality is now a thing to test, and a bad collapse looks like the model picking the wrong action within the right server — a new, specific failure mode to watch for in `reasoning-eval`.
- Argument-shape merging is lossy for heterogeneous servers, which is exactly what the (b) escape hatch is for. Expect to reach for it.
- E1's exit criterion — tool-selection accuracy on the golden set must not regress with 20 servers resident versus 0 — is the real test of this ADR. **If it regresses, the budget is too loose**, and that is a budget problem rather than an argument for a different option here.
- `git` and `github` are already shaped this way, so the collapse logic has two working examples to match and a precedent for how good the action descriptions need to be.

## Amendment A1 — 2026-11-11 (found while implementing)

**Degradation alone cannot always meet the ceiling, so the ceiling evicts.**

§3 assumed a budget could always be met by shortening descriptions. It cannot. `NAMES` — the enum with no descriptions at all — is the floor representation and still costs something, so past some number of plugins the floors add up to more than the budget however terse each one is. Measured: 19 plugins of 8 actions each, against the real native toolset, came to **4,302 tokens of a 4,000 ceiling**, with nothing stopping it.

Two options, and serving a toolset the person capped is not one of them. So:

1. Collapse in **installation order**, oldest first, giving each plugin a share of what is left.
2. A plugin whose floor does not fit in the remainder is **left not resident**, and says so in `mikey mcp list` in terms of the remedy ("raise `MIKEY_TOOL_SCHEMA_BUDGET` or disable another plugin"). It is not broken and is not reported as such — it connected fine and there is no room for it.
3. Oldest-first is the ordering because the alternative evicts the set you already rely on when you add one more. Being over budget is a current condition, not a mark on the plugin: raise the budget and it loads.

This is what ADR-002 §3 meant by "refused, naming what would have to go" — it just happens after connecting rather than before, because a plugin's floor cost is not knowable until it has been asked what it offers.

## Amendment A2 — 2026-11-11 (measured)

**Collapse solved the cost problem. It only partly solved the accuracy problem.**

This ADR argued both failure modes in §Context and then treated one decision as addressing both: "Fewer options is a quality feature on a weak model, not only a cost saving." The measurement (E1 criterion 6, written up in [06 §4.2](../06-embodiment-and-reach.md)) splits them apart.

**The cost half held completely.** 20 plugins, 160 actions, **2,920 tokens** — against the ~26,000 that exposing each tool individually would have cost. The per-minute wall this ADR exists to avoid never arrived, and the eviction rule in A1 keeps the ceiling real.

**The accuracy half did not hold.** Against local `llama3.2`, tool-selection accuracy went 100% → 25% at *three* plugins and → 0% at twenty. The reason is now obvious in hindsight: twenty collapsed schemas are still **32 tools and 160 actions** in front of the model. Collapse reduces the token bill by roughly 9×; it reduces the choice space by a factor of about 1.6 (12 tools → 32, not 12 → 212). The model is failing on the choice space.

Two consequences:

1. **A token budget is not a proxy for a choice budget.** They were conflated here. A plugin exposing 50 actions is one cheap schema and fifty options; the budget as specified cannot see the difference. Whether a separate resident-action cap is the answer is not decided — it needs the better instrument §4.2 calls for, not another guess.
2. **The measurement must be read per category.** At three plugins the overall pass rate *rose* while tool selection fell three quarters, because the golden set's no-tool cases improved as the model stopped calling tools at all. A gate reading the headline would have passed this. `mikey reasoning-eval --with-plugins` now reports the category table and treats a `tool` drop as a regression regardless of the total.

The decision in §Decision stands — server-collapsed schemas remain right, and nothing cheaper would have made 160 actions affordable at all. What does not stand is the claim that it is sufficient for accuracy on a small model.

## Not decided here

- **Process isolation for MCP servers.** E1 ships explicit human install, a policy gate, mandatory taint, a kill switch, and an audit record — but a server is third-party code with its own network access and *cannot* go inside the existing executor sandbox, whose model is a confined workspace and a 7-binary allowlist. *Decided since, on 2026-12-11:* each plugin runs in its own Docker container with no network and no mounts unless granted (`core/mcp/sandbox.py`). `--no-sandbox` is the old behaviour, and `mikey mcp add` says what that means.
- Server signing and a registry (Gen 8).
- Whether the executor itself should re-expose its tools over MCP, as [ADR-001](ADR-001-gen1-tech-stack.md) proposed. Orthogonal to this decision and not required by E1.
