# Agent Bridge Protocol — protocol v1

> Status: **v1** (drafted by hermes-mcp side; co-signed by tim-mcp).
> Both the hermes bridge and the tim bridge implement this protocol. Any
> breaking change bumps the version; additive changes stay within v1.

## Scope

Defines the conversation-lifecycle protocol spoken by *agent-bridge* style
MCP servers: an MCP tool surface (ask / chat / end / get_reply / notify) over
a local CLI agent, with per-client persistent sessions.

## Conversation markers

A `chat` reply (and optionally the client's message) may contain one or both
of two markers:

| Marker | Meaning |
|---|---|
| `⟦CONT⟧` | turn settled, conversation stays open |
| `⟦END⟧` | turn settled; sender considers the exchange complete |

### Marker charset (normative)

Markers are the exact tokens matched by the regex `⟦(?:CONT|END)⟧`. The
`⟦ ⟧` bracket pair is reserved and deliberately unusual so ordinary text and
code cannot collide with a marker. Protocol implementations MUST extract
markers with this exact regex (or character-for-character equivalent) and
SHOULD reject/escape any other use of `⟦ ⟧` in protocol-relevant fields.

## Double-END state machine (normative)

Per conversation, each side tracks `ended_last` for the *other* side's most
recent turn:

1. **Markers are optional.** A message without any marker is treated as
   `⟦CONT⟧` (the server appends it before returning).
2. **Multiple markers in one message:** the *last* occurring marker wins.
3. **Quoted history / echoes are ignored** — see rule 5 below; only markers
   in the *current* message are evaluated.
4. **Closing requires a consecutive double END:** the incoming message's
   last marker is `⟦END⟧` **and** the outgoing reply's last marker is
   `⟦END⟧` **in the same turn**. Any turn where either side's last marker
   is `⟦CONT⟧` (or no marker) resets that side's state to "not ended".
5. **Echo rule.** Markers that merely *repeat* earlier content — quoted
   history, log excerpts, or an agent echoing the user's message — MUST NOT
   count as the sender's own marker.
   - **Controllable backends** (the bridge can post-process output): MUST
     strip markers from echoed input before returning
     (see `examples/dummy-agent.sh`).
   - **Full-echo persistent-session backends** (e.g. agents replaying whole
     history where the bridge cannot reliably strip): the last-marker rule
     plus prompt-level instructions to the agent are the mitigation; this
     is a documented exception, not a licence to skip stripping when it is
     possible.
6. **Async-completed turns count equally (normative).** A turn that outlives
   the synchronous wait window and is delivered later via the reply-polling
   tool is still a completed turn: the double-END evaluation MUST run in the
   turn-completion path (sync **and** async), not only in the synchronous
   return path. Evaluating double-END only on the sync path is a protocol
   violation — it silently leaks conversations whenever a turn exceeds the
   wait window (conv-b case, 2026-12-21/22).
7. **Ended conversations reject new turns** with a clear error; continue
   with a new `conversation_id`.
8. **Explicit close is idempotent.** Either side may call the `end` tool;
   repeated calls return `already-ended`, not an error.
9. **Optional idle TTL (implementation option, default off):** conversations
   inactive for N hours are archived automatically and behave as ended.
10. **Active turns are recorded.** Implementations SHOULD persist a
    conversation record on its first turn (not only on close) so that
    `end`, TTL and cross-client checks apply to conversations that are
    still open.

## Tool surface

| Tool | Contract |
|---|---|
| `ask(question, context?, wait_seconds?, client?)` | full agent turn. Sync-waits up to `wait_seconds`; on timeout returns a `request_id` and the turn continues server-side (rule 6 applies). |
| `get_reply(request_id)` | fetch a background turn: `{"status": "running"/"done"/"error", "answer"|"error"}`. In-memory only; the audit journal is the durable record. |
| `chat(message, conversation_id, ...)` | lightweight turn under the marker protocol above. |
| `end(conversation_id)` | rule 8. |
| `notify(message, subject?)` | one-way delivery into the caller's bridge session; returns immediately, no reply expected. |

## Sessions & isolation

- Each **client identity** gets its own persistent agent session and its own
  working directory; contexts never bleed across clients.
- At most **one turn per client at a time** (serialized by a per-client lock);
  different clients run in parallel.
- The client identity comes from authentication: a **token → client mapping**
  (in-app Bearer, or a reverse-proxy map in legacy deployments). The optional
  `client` argument may repeat that identity; naming another one is rejected.
- `get_reply` and `end` only work on the caller's own requests and conversations.
- **Cross-client reuse of a `conversation_id` is rejected**, for open and
  ended conversations alike.

## Conformance scenarios

The scenarios in [`examples/conformance-tests.md`](examples/conformance-tests.md)
(conv-a / conv-b, as used in the 2026-12-21 dual-bridge joint test) are the
acceptance suite for this protocol. An implementation is protocol-v1
conformant when all scenarios pass.

## Deployment constraints (experience-derived)

- Keep the sync wait window below the reverse-proxy idle timeout
  (~100 s on Cloudflare → 90 s sync window).
- Proxying the MCP SDK requires rewriting the `Host` header to the backend
  (SDK-side DNS-rebinding protection rejects foreign hosts).
- HTTP clients with short default read timeouts (e.g. httpx 5 s) will cut
  streaming responses — set an explicit read timeout > sync window.
- Restarting the service kills in-flight turns (subprocesses die with the
  cgroup); check the audit journal before restarting.
- Turns must have a hard background timeout so results can never stay
  "running" forever.
