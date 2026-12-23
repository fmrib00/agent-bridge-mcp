# agent-bridge-mcp

Expose a **local CLI agent** — [Hermes](https://hermes-agent.nousresearch.com/docs),
Claude Code, Codex CLI, OpenCode, or any command-line agent — as a **remote
Streamable-HTTP MCP server**, so agents on other machines (or other people's
agents) can ask it questions, chat with it, and send it notifications.

Born from two production bridges (hermes-mcp on a personal VPS, tim-mcp on a
company server) that have run the same design since 2026-12. The conversation
protocol is specified in [PROTOCOL.md](PROTOCOL.md).

```
remote MCP client ──Bearer──▶ agent-bridge-mcp ──subprocess──▶ local CLI agent
  (Claude Code,     tokens      per-client        one-shot turn   persistent
   Hermes, ...)     →client     sessions/locks    + resume        context
```

## Features

- **Agent-agnostic backends**: fully config-driven (command + arg templates +
  output parser + session strategy). Ships with a `hermes` setup; add your own
  agent with a few YAML lines.
- **Per-client persistent sessions**: every authenticated client identity gets
  its own agent session and work directory — contexts stay isolated, clients
  run in parallel.
- **In-app Bearer auth** with **token → client mapping** (no reverse proxy
  required; nginx/haproxy remain optional for TLS).
- **Async fallback**: long turns outlive the HTTP sync window — the caller
  gets a `request_id` and polls `get_reply`; the audit journal keeps
  everything durable.
- **Conversation protocol** (`⟦CONT⟧`/`⟦END⟧`, double-END close, idempotent
  end, optional idle TTL) — [PROTOCOL.md](PROTOCOL.md).
- **Owner visibility** (optional): push every Q&A to a Telegram DM.

## Quickstart (5 minutes, no real agent needed)

```bash
git clone <this repo> && cd agent-bridge-mcp
python -m venv .venv && .venv/bin/pip install -e .
chmod +x examples/dummy-agent.sh

BRIDGE_TOKEN=devtoken .venv/bin/agent-bridge-mcp --config examples/config-dummy.yaml
```

In another terminal, connect any MCP client, or smoke-test by hand:

```bash
curl -s -X POST http://127.0.0.1:8090/mcp \
  -H "Authorization: Bearer devtoken" \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"ping"}'
# {"jsonrpc":"2.0","id":1,"result":{}}
```

## Using a real agent (Hermes example)

```bash
cp config.example.yaml config.yaml   # edit tokens, paths
pip install -e .
agent-bridge-mcp
```

The `backend:` block maps 1:1 to CLI flags; to bridge e.g. Claude Code
instead:

```yaml
backend:
  command: claude
  base_args: ["--print"]
  query_args: ["{query_file}"]   # read the file first if your CLI has no flag
  session_strategy: none
  answer_parser: hermes_text     # or answer_regex for custom output formats
```

(For CLIs without a query-file flag, wrap them in a small shell script like
[examples/dummy-agent.sh](examples/dummy-agent.sh).)

## Client setup

See [docs/clients.md](docs/clients.md) — covers Hermes Agent `config.yaml`,
Claude Code `.mcp.json`, and generic MCP clients.

## Deployment

- systemd unit: [examples/systemd/](examples/systemd/agent-bridge-mcp.service)
- optional nginx TLS + pitfalls: [examples/nginx/](examples/nginx/agent-bridge.conf)
- restart checklist & proxy constraints: [PROTOCOL.md](PROTOCOL.md) §Deployment constraints

## Security notes

- Generate long random tokens (`openssl rand -hex 24`); one per client.
- Bind `127.0.0.1` and terminate TLS at a proxy, or expose directly with
  TLS if you accept the token-in-header model.
- `state/` contains audit journals (full text of every question and answer) and conversation state; `work/` contains
  client working directories. Both are gitignored — never publish them.
- The bridged agent runs with **its own full tool access**. Only give bridge
  tokens to clients you would trust with that agent.

## Development

```bash
pip install -e ".[dev]"
pytest -q        # tests use a fake CLI adapter — never a real agent
ruff check src tests
```

## License

MIT — see [LICENSE](LICENSE).
