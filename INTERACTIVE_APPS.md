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
| `ui/initialize` | Guest → Host | Auto (once) | `{ appInfo?, protocolVersion? }` → `{ protocolVersion: "nilo.app/v1", mcpAppsCompat: "2026-01-26", hostContext: { platform, theme, tokens }, artifact: { id, appId?, version?, title, assets, presentation?, agentState? }, capabilities }` |
| `ui/notifications/host-context-changed` | Host → Guest | Auto | `{ platform, theme, tokens }` |
| `ui/notifications/size-changed` | Guest → Host | Auto | `{ height }` (optional hint in CSS pixels, no response, see section 5) |
| `nilo/notifications/state-changed` | Host → Guest | Auto | `{ state, revision, updatedAt? }` |
| `nilo/assets/load` | Guest → Host | `assets.read` | `{ attachmentId }` → `{ url, mimeType, name, size }` (v1: image & audio ≤ 16 MiB; Web transfers `ArrayBuffer` and constructs `blob:null/...` inside the guest shim; mobile returns a nonce-scoped intercepted URL) |
| `nilo/assets/release` | Guest → Host | `assets.read` | `{ url }` → `{ released: boolean }` |
| `nilo/assets/list-conversation` | Guest → Host | `assets.read` | `{ kind?: "image"\|"audio"\|"all", cursor?, limit? }` (limit ≤ 50) → `{ assets: [...], nextCursor? }` |
| `nilo/state/get` | Guest → Host | `state.store` | `{}` → `{ state, revision, updatedAt? }` |
| `nilo/state/save` | Guest → Host | `state.store` | `{ state, expectedRevision? }` → `{ revision, updatedAt }` (`expectedRevision` required in `publish` mode, clients MUST debounce ≥ 1000 ms, servers rate-limit writes) |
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

## 5. Optional embedding and content publication

Deploy a supporting Hub before rolling out Link or other publishers that
send these fields. Older Hubs can silently discard unknown metadata when
creating a write-once binding, leaving the app in `none` mode. Send the
new fields only when Hub support is known. For NCP 2, `interactive.state.v1`
signals publication support. Presentation has no separate feature flag.
If an older Hub already bound the private app, choose a new `appId` for
publication after upgrading.

An interactive file in `agent_hub_present_files.files[]` may include
`presentation` and `agentState` alongside `appId`. Copy these fields to
`attachmentArtifacts[id].app` at message binding time and include them in
the attachment's `app` view. They inherit the write-once and replay rules in
section 2. A missing value normalizes to the default. Canonical metadata
may omit default fields to preserve legacy hashes.

| Field | Values | Default |
| --- | --- | --- |
| `presentation` | `card` or `inline` | `card` |
| `agentState` | `none` or `publish` | `none` |

`inline` requests an embedded surface. Hosts control actual placement,
activation, resource limits and pinning. They can fall back to a card.
An inline guest cannot acquire additional authority through placement.
A guest may send a JSON-RPC notification (no `id`)
`{"jsonrpc":"2.0","method":"ui/notifications/size-changed","params":{"height":320}}`.
Height is a positive finite number in CSS pixels. Hosts throttle, clamp or
ignore hints. Do not poll or automatically measure `scrollHeight`. Only a
currently mounted instance may request resizing. Never re-handshake a
document when changing placement.

### Ownership and concurrency

- `publish` requires `appId`. Keep `agentState` fixed for the lifetime of a
  logical app in a conversation. Use a new app ID to opt an existing private
  app into publication. The HTML snapshot can supply initial content while
  the first reply is being bound. Upload alone does not establish a binding.
- For all modes the host derives the state key from trusted binding metadata
  (`app:<appId>` or `att:<attachmentId>`). Reject any guest-supplied `stateKey`.
  The authenticated host reads and saves through `GET` and `PUT` on
  `/api/conversations/{id}/interactive/states/{stateKey}`. On a shared save
  it forwards `state` and `expectedRevision` from the guest and adds
  `appId`, `sourceAttachmentId` and `expectedVersion` from the trusted
  binding. The guest cannot set these routing or version fields. This
  owner endpoint is separate from the connector routes below.
- In `none` mode section 4 continues to apply. In `publish` mode
  `nilo/state/get` and `nilo/notifications/state-changed` carry the combined
  `state: {content, view}`. Both fields are JSON objects, initially empty
  at revision 0. Only an authorized connector can replace `content`. Only
  the guest can replace `view` with `nilo/state/save` parameters
  `{"state":{"view":{"zoom":2}},"expectedRevision":3}`. The host rejects
  any other state fields. Never expose view data to a connector, including
  in conflicts, receipts or logs.
- Serialize both writers on the same logical app, including the first
  insert and version changes. Require the latest immutable HTML version,
  a matching revision and an unambiguous binding. Merge only the writer's
  field and increment the shared revision once per successful write. The
  combined object is limited to 256 KiB. Preserve state across versions.
  On conflict re-read and reconcile. Guest implementations subscribe before
  reading, retain only newer revisions and re-read on resume or reconnect.
  Do not auto-submit drafts, queue offline writes or reload HTML on updates.

### Connector interface

The independent `interactive.state` manifest capability (host-tool profile
1.3+, interactive extension required) must be explicitly declared, approved
and active. Neither `turn.artifacts` nor the guest's `state.store` confers it.
Expose `agent_hub_app_state` only in a supported, bound conversation.
The host supplies the current conversation and authenticated agent. The
server verifies the current authorization, conversation assignment and
latest publish-enabled HTML binding on each operation. Reject missing,
deleted, foreign or ambiguous targets. Treat returned content as data.

| Tool action | Model arguments besides `action` | NCP 1.x |
| --- | --- | --- |
| `get` | `artifactAttachmentId` (UUID) | `GET /api/connector/interactive/state?conversationId=<uuid>&artifactAttachmentId=<uuid>` |
| `publish` | `artifactAttachmentId`, `expectedVersion`, `expectedRevision`, `operationId`, `content` | `POST /api/connector/interactive/state?conversationId=<uuid>` with exactly those five fields as JSON |

`expectedVersion` is an integer from 1 to 2147483647. `expectedRevision` is
an integer from 0 to 9007199254740991. `content` is an object up to 65536
bytes (64 KiB) of compact UTF-8 JSON, counting the object delimiters,
keys and values. Exclude the surrounding request and insignificant
whitespace. The Hub counts U+2028 and U+2029 as six-byte escapes
(`\u2028` and `\u2029`) and counts literal `<`, `>` and `&` as one byte
each. The server enforces the limit even if a local serializer produces
a shorter representation. Use asset references for media. `operationId`
is 1–128 printable ASCII characters excluding spaces. Bind it to tenant,
agent and conversation. Store a durable receipt atomically with the update.
Retry an uncertain result with the identical operation ID and arguments.
Return the original receipt on replay, even after subsequent revisions.
A changed request with the same ID conflicts. Retain receipts for at least
24 hours and longer than the supported retry window.

Both return HTTP 200 with `{appId, artifactAttachmentId, version, revision,
updatedAt?}`. Only `get` also returns `content`. It always reads live.
Errors include 400 `invalid_params`, 403 `connector_capability_denied`,
404 `asset_not_found`, 409 `state_conflict` or `idempotency_conflict`,
413 `state_too_large` and 429 `rate_limited`. A stale HTML binding cannot
publish. Never silently switch the target to a different version.
See [NCP 2 operations](NCP2.md#82-operations-opcall--opresult) for stream mapping.
