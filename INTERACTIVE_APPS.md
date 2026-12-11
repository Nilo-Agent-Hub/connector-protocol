# Nilo Interactive Apps (`nilo.app/v1`)

This specification defines the vendor-neutral contract for delivering and running sandboxed interactive HTML artifacts across Web and native mobile hosts in NCP 1.4+ and NCP 2.

---

## 1. Core Security Invariant

> **Sandbox-accessible data MUST be a subset of what the conversation's agent is already authorized to read (plus media generated inside the same conversation under explicit user confirmation).**

Hosts enforce three non-negotiable boundaries:

1. **Zero host credential exposure**: Interactive HTML executes in an opaque sandbox (Web) or non-persistent isolated WebView (mobile) with no access to host cookies, bearer tokens, storage, or host DOM.
2. **Strict conversation scope**: Every asset read, state read/write, compose action, and capability invocation is bound server-side to `(tenantId, conversationId, artifactAttachmentId)`. A sandbox never supplies `conversationId` as authority.
3. **Zero silent external side effects**: Composer prefill never auto-sends; sending a message (`ui/message`) or invoking a cost-bearing/mutating tool (`tools/call`) requires explicit capability declaration in the artifact's write-once metadata plus host-native confirmation showing the actual content being sent or executed.

### Honest Web Network Egress Model

Modern browsers do not implement CSP `navigate-to` or `prefetch-src`, and `sandbox="allow-scripts"` does not prevent an inner frame from navigating itself (for example `location = "https://..."`). WebRTC ICE/STUN and `dns-prefetch` also fall outside `connect-src 'none'`.

Therefore:

- **Web network egress blocking is explicitly best-effort.** Hosts MUST still apply deny-by-default CSP (`default-src 'none'; connect-src 'none'; img-src data: blob:; media-src data: blob:; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-src 'none'; object-src 'none'; worker-src 'none'; form-action 'none'; base-uri 'none'`), omit `allow-same-origin` / `allow-popups` / `allow-top-navigation` / `allow-forms` / `allow-downloads`, strip `<meta http-equiv="refresh">`, and enforce a **double-iframe** layout so `document.write()` cannot weaken the outer CSP.
- **Single-handshake invariant (REQUIRED)**: Each mounted interactive panel permits at most one `MessagePort` handshake. If the inner iframe fires a second `load` event (indicating self-navigation), the host MUST immediately close the `MessagePort`, reject further bridge calls, and show a load failure state so an external page can never acquire `window.nilo`.
- **Parent-side validation**: All JSON-RPC schema validation, capability checks, and conversation scoping MUST happen in the trusted host and server, never inside the untrusted guest shim.

### Mobile Native WebView Isolation Invariants

Native mobile hosts rendering `role: "interactive"` HTML artifacts MUST:

- Serve the HTML document itself through a host-intercepted scheme/virtual origin carrying an HTTP **`Content-Security-Policy`** header (rather than `loadHTMLString` relying solely on `<meta>` CSP, so `document.write()` cannot bypass CSP).
- Use non-persistent storage (`WKWebsiteDataStore.nonPersistent()` on iOS; `domStorageEnabled=false`, `databaseEnabled=false`, `allowFileAccess=false`, `allowContentAccess=false` on Android).
- Block external `http://` / `https://` subresource and navigation requests at the platform layer (`WKContentRuleList` + `WKNavigationDelegate` on iOS; `shouldInterceptRequest` + `setBlockNetworkLoads` verification on Android) and terminate the bridge on any second document load.
- Bind intercepted document and asset URLs to a per-instance 128-bit random `sessionNonce` and stream authorized bytes directly from host cache/API without exposing gateway tokens or using Base64 IPC for large media.

---

## 2. Artifact Metadata & Write-Once Binding

Binary upload endpoints (`POST /api/v2/machine/uploads` in NCP 2; `POST /api/attachments` in NCP 1.x) remain pure byte uploads.

When binding attachments to a message (`message.commit.body`, `op.call(message.create)`, `op.call(message.update)` in NCP 2; compatibility message publish/patch in NCP 1.x), connectors may pass optional `attachmentArtifacts`:

```json
{
  "attachmentIds": ["<html-uuid>", "<img-uuid>"],
  "attachmentArtifacts": {
    "<html-uuid>": {
      "title": "Storyboard Canvas",
      "role": "interactive",
      "app": {
        "appId": "storyboard-canvas",
        "summary": "6 frames with version comparison",
        "capabilities": ["assets.read", "chat.compose", "state.store", "media.image.generate"],
        "assetIds": ["<img-uuid>", "<existing-conversation-asset-uuid>"],
        "assetAliases": {
          "<img-uuid>": "frame-1"
        }
      }
    }
  }
}
```

### Binding Invariants

1. **Interactive snapshot constraint**: `role: "interactive"` MUST reference an immutable HTML snapshot (`.html`/`.htm` or `text/html`), ≤ 2 MiB, never a live `remote` file reference.
2. **Write-once immutability**: Once written on `(messageId, attachmentId)`, `attachmentArtifacts` MUST NOT be mutated or broadened by subsequent patches. Replaying identical metadata is idempotent; conflicting metadata MUST return `409 conflict`. Subsequent text-only streaming patches preserve existing metadata.
3. **Asset pointer rule**: Every ID in `app.assetIds` (max 50, unique UUIDs) MUST belong to the union of attachments bound in the same submission and the conversation's existing immutable asset set. Live remote file references are rejected. `app.assetIds` never expands read scope across conversations or tenants.
4. **Immutable `appId` versioning**: When `app.appId` (`^[a-z0-9][a-z0-9._-]{0,63}$`) is present, the Hub assigns a monotonically increasing 1-based `version` atomically per `(tenantId, conversationId, appId)` at bind time. Assigned versions are immutable and never renumbered if older messages are patched.

---

## 3. Capability Model

| Capability | Default Granted | Host Confirmation Required | Description |
| --- | --- | --- | --- |
| `assets.read` | Yes | No | Read conversation-scoped images/audio (≤ 16 MiB) and list conversation assets |
| `state.store` | Yes | No | Read and save bounded per-app UI state (JSON ≤ 256 KiB, optimistic `revision`) |
| `chat.compose` | Yes | No | Prefill the conversation composer with text, verified `attachmentIds`, and optional context |
| `ui.message` | No (explicit) | Yes (every call) | Send a user message after host confirms the actual text and attached context |
| `media.image.generate` | No (explicit) | Yes (optional RAM-only per-panel session grant) | Generate an image under conversation authorization and rate/concurrency limits |
| `media.speech.generate` | No (explicit) | Yes (optional RAM-only per-panel session grant) | Generate speech audio under conversation authorization and rate/concurrency limits |
| `space.items.read` | No (explicit) | No | Read items belonging to the conversation's bound space |
| `space.items.create` | No (explicit) | Yes (showing full title and body) | Create an item in the conversation's bound space |

RAM-only per-panel session grants ("do not ask again while this panel is open") MUST live strictly in memory for the active panel instance and MUST be revoked immediately on panel close, conversation switch, page reload, or version switch. At most one confirmation prompt may be active per panel.

---

## 4. Runtime Bridge (`nilo.app/v1` — JSON-RPC 2.0)

Overlapping lifecycle, message, and tool methods adopt the official **MCP Apps (`io.modelcontextprotocol/ui`, `2026-01-26`)** method names; Nilo-specific conversation asset, state, and composer methods live under `nilo/*`.

### Requests & Notifications

| Method | Direction | Capability | Parameters → Result |
| --- | --- | --- | --- |
| `ui/initialize` | Guest → Host | Auto (once) | `{ appInfo?, protocolVersion? }` → `{ protocolVersion: "nilo.app/v1", mcpAppsCompat: "2026-01-26", hostContext: { platform, theme, tokens }, artifact: { id, appId?, version?, title, assets }, capabilities }` |
| `ui/notifications/host-context-changed` | Host → Guest | Auto | `{ platform, theme, tokens }` |
| `nilo/notifications/state-changed` | Host → Guest | Auto | `{ state, revision, updatedAt? }` |
| `nilo/assets/load` | Guest → Host | `assets.read` | `{ attachmentId }` → `{ url, mimeType, name, size }` (v1: image & audio ≤ 16 MiB; Web transfers `ArrayBuffer` and constructs `blob:null/...` inside the guest shim; mobile returns a nonce-scoped intercepted URL) |
| `nilo/assets/release` | Guest → Host | `assets.read` | `{ url }` → `{ released: boolean }` |
| `nilo/assets/list-conversation` | Guest → Host | `assets.read` | `{ kind?: "image"\|"audio"\|"all", cursor?, limit? }` (limit ≤ 50) → `{ assets: [...], nextCursor? }` |
| `nilo/state/get` | Guest → Host | `state.store` | `{}` → `{ state, revision, updatedAt? }` |
| `nilo/state/save` | Guest → Host | `state.store` | `{ state, expectedRevision? }` → `{ revision, updatedAt }` (clients MUST debounce ≥ 1000 ms; servers rate-limit writes) |
| `nilo/chat/compose` | Guest → Host | `chat.compose` | `{ text, attachmentIds?, context? }` → `{ composed: true }` |
| `ui/message` | Guest → Host | `ui.message` | `{ content: [{ type: "text", text }], _meta?: { attachmentIds?, context? } }` → `{ sent: true, messageId }` |
| `nilo/capabilities/list` | Guest → Host | Auto | `{}` → `{ capabilities }` (effective intersection of declared, authorized, and online capabilities) |
| `tools/call` | Guest → Host | Explicit | `{ name, arguments, _meta: { idempotencyKey } }` → tool-specific result |

### Standard Error Codes (`error.data.errorCode`)

- `unauthorized_capability`
- `user_declined`
- `asset_not_found`
- `asset_too_large`
- `state_conflict`
- `state_too_large`
- `rate_limited`
- `offline`
- `capability_unavailable`
- `confirmation_busy`
- `invalid_params`
- `internal_error`

### Offline Behavior

When the host is offline, cached HTML and cached media assets remain readable via `nilo/assets/load`, while `nilo/state/get`, `nilo/state/save`, `ui/message`, and `tools/call` MUST return `offline` without queuing background writes.
