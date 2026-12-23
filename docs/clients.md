# Connecting clients to an agent-bridge server

Any client that speaks **remote Streamable-HTTP MCP** can connect.

## Endpoint & auth

- **URL**: `http(s)://<host>/<path>/mcp` (whatever your deployment exposes)
- **Auth**: HTTP header `Authorization: Bearer <token>` — wrong/missing token → `401`
- Each token maps to a **client identity** on the server; that identity owns
  a persistent session and work directory. Ask the server owner which client
  name you were mapped to. You never need to pass `client`; naming a client
  other than your own is rejected.

## Hermes Agent (config.yaml)

```yaml
mcp_servers:
  bridge:
    url: "https://bridge.example.com/mcp"
    headers:
      Authorization: "Bearer <TOKEN>"
    timeout: 180          # ask sync-waits up to 90s server-side; leave headroom
    connect_timeout: 30
```

Requires the `mcp` Python package with HTTP client support (`pip install -U mcp`
if you see `mcp.client.streamable_http is not available`).

## Claude Code (.mcp.json)

```json
{"mcpServers": {"bridge": {
  "type": "http",
  "url": "https://bridge.example.com/mcp",
  "headers": {"Authorization": "Bearer <TOKEN>"}
}}}
```

Set `MCP_TOOL_TIMEOUT=300000` for long agent turns.

## Behavior notes

- **Async fallback**: an `ask` exceeding the sync window returns a
  `request_id`; poll `get_reply` later. Results are journalled server-side.
- **Parallelism**: one turn at a time per client; different clients parallel.
- **Protocol**: `chat` replies carry `⟦CONT⟧`/`⟦END⟧` — see [PROTOCOL.md](../PROTOCOL.md).
- Batch your conditions into one `ask`; the agent answers with verified data.

## Smoke test

```bash
curl -s -X POST https://bridge.example.com/mcp \
  -H "Authorization: Bearer <TOKEN>" \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"ping"}'
# {"jsonrpc":"2.0","id":1,"result":{}} == alive
```
