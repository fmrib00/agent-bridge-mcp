# Protocol v1 conformance scenarios (conv-a / conv-b)

The scenarios used in the 2026-12-21 hermes↔tim dual-bridge joint test.
An implementation is protocol-v1 conformant when **all** scenarios below
pass. Run them against a real deployment with any scripted MCP client; the
`⟦⟧` markers can be typed literally in chat messages.

Setup: client `A` (e.g. `claude`) and client `B` (e.g. `tim`), each with its
own token → client mapping.

## conv-a — basic lifecycle

| # | Scenario | Expected |
|---|---|---|
| a1 | `chat("hello", "conv-a")` | reply ends with `⟦CONT⟧`; conversation open |
| a2 | `chat("let's wrap ⟦END⟧", "conv-a")` and agent reply has **no** marker | reply gets auto-`⟦CONT⟧`; **conversation stays open** (single END only settles the turn) |
| a3 | `end("conv-a")` | `ended: conv-a` |
| a4 | `end("conv-a")` again | `already-ended: conv-a` (idempotent, no error) |
| a5 | `chat("again", "conv-a")` | rejected: "conversation conv-a is ended" |
| a6 | `chat("fresh", "conv-a2")` | normal reply under the new conversation_id |

## conv-b — double END & async completion

| # | Scenario | Expected |
|---|---|---|
| b1 | A opens `conv-b`, both sides exchange turns with `⟦CONT⟧` | conversation stays open across multiple turns |
| b2 | A sends `…⟦END⟧`; agent reply's last marker is `⟦END⟧`, but the turn **exceeds the sync window** → caller gets a `request_id` and polls `get_reply` | when the background turn completes, the conversation **is closed** — double-END evaluation must have run on the async completion path (protocol rule 6). Verify server state: `ended=True` |
| b3 | `chat("hello?", "conv-b")` after b2 | rejected: ended (this is the leak this scenario exists to catch — a sync-only double-END implementation would let b3 through) |
| b4 | A sends a message *quoting* an old `⟦END⟧` from history (no fresh marker) | not treated as a closing turn (last-marker + echo rule) |
| b5 | Backend echoes the input containing `⟦END⟧`, agent emits no marker | not a double END — echo markers don't count (rule 5) |
| b6 | Client `B` tries `chat(msg, "conv-b-owned-by-A")` | rejected: conversation belongs to client A |

## Isolation

| # | Scenario | Expected |
|---|---|---|
| i1 | A and B run turns simultaneously | both proceed in parallel; each client's turns serialize |
| i2 | A and B use identical `conversation_id`s | independent state; no cross-client bleed |
