# Agent Bridge Protocol — protocol v1

> Status: **v1 draft** (drafted by hermes-mcp side; co-signed by tim-mcp).
> Both the hermes bridge and the tim bridge implement this protocol. Any
> breaking change bumps the version; additive changes stay within v1.

## Scope

Defines the conversation-lifecycle protocol spoken by *agent-bridge* style
MCP servers: an MCP tool surface (ask / chat / end / get_reply / notify) over
a local CLI agent, with per-client persistent sessions.

## Conversation markers

A `chat` reply (and optionally the client's message) may end with exactly one
of two markers:

| Marker | Meaning |
|---|---|
| `⟦CONT⟧` | turn settled, conversation stays open |
| `⟦END⟧` | turn settled; sender considers the exchange complete |

### Rules (v1)

1. **Markers are optional.** A reply without any marker is treated as
   `⟦CONT⟧` (the server appends it before returning).
2. **Multiple markers in one message:** the *last* occurring marker wins.
3. **Quoted history is ignored.** Only markers in the *current* message are
   evaluated; markers quoted from earlier turns never retrigger. Backends
   whose agents **echo the input** must strip markers from the echo before
   returning (see `examples/dummy-agent.sh`) — an echoed marker must never
   count as the agent's own marker.
4. **Closing requires a consecutive double END:** the incoming message
   carries `⟦END⟧` *and* the outgoing reply carries `⟦END⟧` in the same
   turn. A single END on either side only settles that turn.
5. **Explicit close is idempotent.** Either side may call the `end` tool;
   repeated calls return `already-ended`, not an error.
6. **Ended conversations reject new turns** with a clear error; continue
   with a new `conversation_id`.
7. **Optional idle TTL (implementation option, default off):** conversations
   inactive for N hours are archived automatically and behave as ended.

## Tool surface

| Tool | Contract |
|---|---|
| `ask(question, context?, wait_seconds?, client?)` | full agent turn. Sync-waits up to `wait_seconds`; on timeout returns a `request_id` and the turn continues server-side. |
| `get_reply(request_id)` | fetch a background turn: `{"status": "running"/"done"/"error", "answer"|"error"}`. In-memory only; the audit journal is the durable record. |
| `chat(message, conversation_id, ...)` | lightweight turn under the marker protocol above. |
| `end(conversation_id)` | rule 5. |
| `notify(message, subject?)` | one-way delivery into the agent's bridge session; returns immediately, no reply expected. |

## Sessions & isolation

- Each **client identity** gets its own persistent agent session and its own
  working directory; contexts never bleed across clients.
- At most **one turn per client at a time** (serialized by a per-client lock);
  different clients run in parallel.
- The client identity comes from authentication: a **token → client mapping**
  (in-app Bearer, or a reverse-proxy map in legacy deployments).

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
