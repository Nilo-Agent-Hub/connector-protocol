# Changelog

## Unreleased

Optional inline placement, size hints and a separately granted interactive.state connector tool support versioned content updates while keeping guest view state private. Existing manifests and unshared apps retain their behavior.

The optional notify tool accepts grouped updates, summaries, categories, HTTPS links and two additional priorities after feature negotiation. The existing manifest and legacy calls are unchanged.

NCP 2 `message.commit` accepts optional rich body fields (`kind`, `label`, `proactive`, `process`, `runtimeActivity`) when the Hub lists `commit.rich.v1`, and an optional `clientMessageId`. Plain commits are unchanged.

NCP 2 `op.call` specifies read operations when the Hub lists `op.read.v1`, and `op.result` errors carry an optional HTTP `status` when the route itself refuses the request.

## 1.4.0

Adds write-once interactive artifact metadata (`attachmentArtifacts` on message bind/commit operations, extended `agent_hub_present_files` fields `appId`/`summary`/`assets`/`capabilities`, and read-only `Attachment` metadata) plus the public `nilo.app/v1` runtime bridge contract aligned with MCP Apps (`io.modelcontextprotocol/ui`). Existing NCP 1.0–1.3 manifests and message payloads remain valid.

## 1.3.0

Adds optional host-tool declarations and a shared catalog for Go, Python and TypeScript consumers (including `turn.artifacts` / `agent_hub_present_files`, idempotent `attachmentIds` merging on message PATCH, and `conversation.read` / `agent_hub_conversations` + `agent_hub_conversation_messages`). Existing manifests remain valid.
