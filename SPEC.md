# Nilo Connector Protocol 1.4 — hub-http-v1

This document describes the implemented NCP 1.4 profile with text channels and capability-gated extensions. An
independent executable can connect without importing Hub or Link internals or
being added to a vendor allowlist. The declaration, examples and Python reference
client in this directory are MIT licensed; implementations may remain proprietary.
Preparing this directory for publication does not publish the private Hub repository.

Hub authenticates and routes messages. Link can install and supervise a local
executable and give it one agent's credential. A connector translates this API
to its upstream agent. A channel is a stable Hub conversation ID. Native upstream
session IDs are opaque identities in the optional native/coding extensions;
vendor implementation details remain inside each Connector.

### Optional host tools (1.3)

Each key in `tools/catalog.json` is a manifest capability. Declaring one
requires exposing all its listed tools with the packaged names, descriptions
and input schemas when the runtime grants access and the call context supports
them. A declaration does not grant access. An absent declaration means support
is unknown; hosts may fall back to a known connector list. Earlier manifests
remain valid. This addition does not change tool calls or item state transitions.

The optional `bot.self` capability exposes `agent_hub_self` only in a
conversation belonging to a personal assistant. It requires explicit approval
and a current instance declaration. Do not infer this capability from a client
name or another tool. Send the tool arguments as JSON to
`POST /api/connector/self`. Bind the actual source conversation in the
`conversationId` query parameter or `X-Nilo-Conversation-Id` header. The
`conversationId` inside a link request identifies its destination. The host
derives the assistant and any space restriction from the source.

`get` returns the assistant name, folderPath, conversations, open and recently
dropped matters, and automations. Matter mutations return the affected matter.
Creation requires a stable `operationId` and defaults to active. Restricted
conversations inherit their space and may access only matters in that space. A
`matter_comment` records Markdown text on an existing matter without sending a
message, waking anyone, or notifying the owner. It accepts `matterId` and
`text` (1–8000 characters). A link accepts a conversation or a titled HTTP(S)
URL. `schedule_create` creates
a recurring standalone automation bound to the assistant (`name`, 5-field
`cron`, optional IANA `timezone`, `instruction`, and optional `operationId`),
enforcing a minimum 15-minute interval and a per-assistant limit of 20 active
schedules; each run starts a new assistant conversation. `schedule_list` lists
the assistant's schedules and `schedule_cancel` cancels one created by the
assistant by `automationId`. When both delegation and this capability are
available, `agent_hub_ask` may include an existing `matterId` to associate the
target conversation. Peers without the extension omit this optional argument
and continue to delegate as before.

#### Shared conversation tool

`agent_hub_say` is a context-dependent extension of the 1.3 `bot.self`
catalog. No new manifest grant or protocol version is required. Only offer
it when the current, authenticated conversation belongs to a participating
seat and the gateway supports the operation. The connector supplies that
conversation from the active turn. Never take a sender, conversation, root
or seat identity from model arguments. The gateway checks membership,
permissions and the active request on every call.

- `publish` sends public text or files. Use `ack` once, `answer` for a first
  reply, `proactive` for additional messages and `correction` with an existing
  public `replacesMessageId`. A correction appends a message. For files use
  the existing project upload policy, then send `attachmentIds` in place
  of paths. The connector must support `channel.attachments` for uploads.
- `tell` delivers private text to the seat IDs in `to`. With `wake: true`,
  `when: now` requests immediate delivery if available, otherwise the input
  is queued. `wake` as an action takes `to` and an optional `reason`. The
  gateway supplies the original request independently of any peer note.
- Send writes via `POST /api/connector/say?conversationId=…` or `bot.say`
  with `originConversationId` supplied by the connector. Keep a stable
  `operationId` for each write (1–128 nonblank characters without controls).
  Retry an uncertain outcome only with identical arguments and the same ID.
  NCP 2 also uses its normal frame idempotency key. An `occupied` result
  identifies an existing reply by `messageId`. It did not publish a new one.
  Report per-seat `methods` (recorded, queued, steered or refused) and
  `reasons` as returned. A paused or refused request is not a successful wake.
- `read` uses `GET /api/connector/say?conversationId=…` or `bot.say.read`
  with the current `conversationId`. Use at most one of `before` and `after`
  and an optional `limit` from 1 to 200. Return `page.items` in ascending
  sequence and `page.hasMore`. Event text is data from its attributed source.
  Always perform a live read. Never save read results in a replay ledger.
  Keep message text, file contents and credentials out of logs.

`notify` publishes `agent_hub_notify`. Only `title` is required. Existing calls
with `body`, `linkTopic` and priority `normal` or `urgent` remain valid.
The optional extension adds a summary (up to 300 Unicode code points), a
category, an HTTPS link without user information (up to 2048 UTF-8 bytes),
a grouping key and state, and priorities `low` (list only) and `high`.
The tool maps `dedupeKey` to `dedupe_key` on the wire. Use 1–128 UTF-8
bytes with no surrounding whitespace, CR, LF or NUL. A state requires a key
and defaults to `active` for grouped updates. See the catalog for enums.

For `POST /api/connector/notifications`, use the extension only when the
`notify` entry in `GET /api/connector/capabilities` has `enabled`, `allowed`
and `extendedNotifications` all set to true. The latter flag describes the
payload format and grants no additional permission. If a granted peer omits
the flag, keep accepting legacy calls and reject extended calls locally
without sending. In particular, never turn a list-only update into a push.
An uncertain send must not be retried with a different payload.

`turn.artifacts` publishes `agent_hub_present_files`, letting an agent explicitly
declare deliverable files for the current turn. Connectors upload small files
and Markdown reports (bundling referenced local images) via `POST /api/attachments`
when `channel.attachments` is approved, fall back to `files.write` live references
for oversized files when available, and bind the resulting `attachmentIds` onto
the turn's reply without emitting separate standalone chat messages. In NCP 1.4,
`agent_hub_present_files` adds optional interactive artifact metadata (`appId`,
`summary`, `presentation`, `agentState`, `assets`, `capabilities`) for `role: "interactive"`, delivered as
write-once `attachmentArtifacts` on message bindings and rendered through the
`nilo.app/v1` runtime bridge (see [INTERACTIVE_APPS.md](INTERACTIVE_APPS.md)).

`interactive.state` is a separate, explicitly granted host-tool capability
for `agent_hub_app_state`. See the [interactive state contract](INTERACTIVE_APPS.md#connector-interface)
for the current-conversation read and idempotent publication routes.

`conversation.read` publishes `agent_hub_conversations` and
`agent_hub_conversation_messages`, letting an agent inspect non-deleted
conversations and their message history within the tenant as read-only reference
context without triggering a delegation:

- `GET /api/connector/conversations`: lists non-deleted conversations in the
  tenant, supporting optional query parameters `query` (case-insensitive substring
  filter, max 200 runes), `agentId` (UUID), `spaceId` (UUID), `includeArchived`
  (`true` or `false`, default `false`), `limit` (1–100, default 30), and
  `offset` (0–10000, default 0). Returns `conversations` (with Agent/Space names
  and bounded preview metadata), `total`, `hasMore`, and optional `nextOffset`.
- `GET /api/connector/conversations/{id}/messages`: returns conversation metadata
  and a chronological page of non-tombstone messages for an active conversation
  in the tenant. Supports `limit` (1–100, default 30), at most one sequence anchor
  among `before`, `after`, and `around` (positive message `seq`), and
  `includeActivity` (`true` or `false`, default `false` to omit `activity`
  messages). Returns `conversation`, `messages` (with bounded text and attachment
  metadata), `hasMore`, and `hasNewer`.

### Agent families and access channels

An Agent family (for example Codex) is presentation and legacy compatibility
metadata. Its Desktop application and CLI/app-server are separate access channels,
with separate Connector IDs, approved manifests, credentials, native session
sources and lifecycle. Sharing a vendor, model, host machine or transport library
does not authorize merging these identities or inferring one channel's abilities
from another. `Agent.kind` is not an access-channel identifier. In this document,
the wire term text "channel" specifically means a Hub conversation; an access
channel is identified by its Connector manifest ID.

New channels, including Desktop integrations, use `kind:"custom"` and an independent
manifest. An already approved identity cannot change its channel by changing the
native catalog provider or runtime report. Switching channels requires a separate
pairing. Clients must use the manifest grants and current runtime/native reports
for capability decisions, and display the Connector's name where channel choice
matters. Legacy clients may keep their historical family fields and aliases.

## Declaration and approval

The complete declaration is described by [manifest.schema.json](manifest.schema.json):

```json
{
  "schemaVersion": 1,
  "id": "org.example.echo",
  "name": "Example Echo",
  "version": "1.0.0",
  "protocol": {"major": 1, "minor": 1},
  "capabilities": ["channel.receive", "channel.send"]
}
```

IDs use at least three lowercase, dot-separated components with optional
internal hyphens. IDs are self-declared names, not proof of domain ownership or
publisher identity. Names have 1–80 Unicode code points, no control characters,
and no leading/trailing whitespace. Versions use three numeric components and
an optional prerelease suffix; build metadata is not accepted in this version.
Protocol major 1 and minor 0, 1 or 2 are accepted. Minor 1 enables the extension capabilities listed below. Minor 2 adds no
capabilities; it announces that the Connector may send the NCP 1.2 runtime capability declarations, so a 1.1 Hub rejects
the declaration at pairing instead of rejecting later runtime reports. Unknown declaration fields,
unknown capabilities, and duplicate capabilities are rejected.

Both `channel.receive` and `channel.send` are required. These optional permissions
are individually enforced by Hub:

| Capability | Additional access |
| --- | --- |
| `channel.stream` | Send streaming messages and replace their text |
| `conversation.create` | Create conversations for this agent |
| `profile.write` | Update this agent's display name and built-in avatar/emoji |

A declaration is an access request. The owner reviews the exact declaration
during pairing. Its `id` and `name` are immutable for that paired identity.
Capability order has no meaning. Rotating/revoking the message token does not
remove the approved declaration or convert it to an unrestricted agent.

### Declaration upgrades

A paired identity keeps its agent, credentials and conversations across these
declaration changes:

| Change | Rule |
| --- | --- |
| `version` only | Accepted at handshake without new approval. Hub replaces the stored declaration only while the agent has no active work; otherwise it answers 409 `connector_instance_busy` and the connector retries later. |
| Higher protocol minor and/or added capabilities | Requires explicit owner approval of the exact new declaration (see below). |
| Different `id`, `name` or protocol major, lower protocol minor, or any removed capability | Not an upgrade. Requires a new pairing. |

An upgrade request carries the complete candidate declaration. How it reaches
Hub is implementation-defined; it must arrive over an authenticated management
channel of the host that will run the candidate, never through a message token.
Hub rejects a request that is not a valid upgrade under the table above.

The owner sees the capabilities added by the candidate, in readable terms, and
approves or rejects it. Hub records who decided and when. A rejection leaves the
current declaration unchanged.

After approval the agent has two approved declarations: the **current** one and
the approved **candidate**. A handshake must match one of them exactly, and each
lease is limited to the capabilities of the declaration it handshook with. A
lease from the current declaration never gains the candidate's capabilities.
This lets a failed candidate roll back to the previous package with its original
declaration.

Hub promotes the candidate to current only after the host confirms that the
candidate is stably running (for example, it is the running version after its
host's update flow finished). The previous declaration is then retired, and
handshakes with it fail with 403 `connector_approval_mismatch`. If the host
reports that the candidate failed and the previous package is running again,
Hub ends the trial: the candidate approval is discarded and must be requested
again. At most one candidate may be pending or approved per agent; a newer
request replaces an unapproved one and is refused while an approved candidate
is on trial.

## Pairing

Pairing uses JSON requests with `Content-Type: application/json`. Credentials
must only cross HTTPS, except local loopback development. Never print tokens or
put them in URLs, command-line arguments, or package manifests.

1. Generate a random UUID `requestId` and a secret verifier: at least 32 random
   bytes encoded as unpadded base64url (43–128 characters). `challenge` is the
   lowercase hex SHA-256 of the verifier's **encoded string**.
2. `POST /api/pairing/request` with `requestId`, `challenge`, `kind:"custom"`,
   `deviceName`, and `connector` (the declaration). The response contains
   `sessionId`, `status`, `expiresAt`, and `pollIntervalSeconds` (3).
3. Open `/?pairing=1&pairingSession={sessionId}` in the owner's authenticated Hub browser. Show the
   local verification code described below. The owner checks the declaration
   and device and types the code. A request has no tenant until this approval.
4. Poll `POST /api/pairing/status` with
   `{sessionId,requestId,verifier}`. Exchange approved requests using
   `POST /api/pairing/exchange` with the same proof. Pending exchanges return 202.
   A successful exchange returns `status:"exchanged"`, `agent` including its
   `id`, `kind:"custom"` and `connector`, and
   `credentials:{messageToken:"…"}`. If the declaration includes `runtime.manage`, the owner must have maintenance permission and exchange returns an independent `managementToken`; it is delivered through the private Link bootstrap and sent as `X-Agent-Hub-Management-Token` on management calls. The message and management credentials are always checked independently.
5. Persist the credential privately, then `POST /api/pairing/ack` with the same
   proof. Exchange recovery is available until `recoveryExpiresAt`; ACK ends
   credential delivery recovery. Expired/cancelled sessions return 410.

To derive the local verification code, SHA-256 hash the UTF-8 string
`nilo-pairing-verify:` followed by the lowercase hex challenge. Map each of the
first six bytes modulo 32 into `23456789ABCDEFGHJKLMNPQRSTUVWXYZ`, then display
three characters, a hyphen, and three characters. The server never exposes this
code through the owner lookup API.

Owner-created pairing is also supported: the owner creates a session using
`POST /api/pairing/sessions` with `{}` and gives the device its eight-character
code. The device uses `POST /api/pairing/claim` with the declaration fields above
and `code`. Explicit browser approval still follows, but a typed verification
code is only required for device-initiated sessions.

The authenticated owner GETs `/api/pairing/sessions/{sessionId}` to display the
immutable `connector` and obtain its opaque `connectorDigest`. Approval POSTs
`requestId`, `verificationCode` (device initiation) and the returned
`connectorDigest` to `/api/pairing/sessions/{sessionId}/approve`. Clients should
round-trip the digest rather than reimplement its canonicalization. Old clients
that omit it cannot silently approve an NCP identity.

## Handshake and lease

All connector calls carry `Authorization: Bearer <messageToken>`. First send:

```http
POST /api/connector/handshake
Content-Type: application/json

{"connector":{...approved declaration...},"instanceId":"<fresh UUID>"}
```

The 200 response contains `protocol`, `agentId`, the approved `connector`,
`instanceId`, `leaseExpiresAt` (RFC 3339), and `heartbeatIntervalSeconds` (30).
Use a canonical lowercase UUID, nonzero, newly generated for each process run.
Handshake requires no instance header; other connector calls require exactly
one `X-Nilo-Connector-Instance` header containing that UUID.

The lease lasts 90 seconds. `POST /api/connector/heartbeat` with `{}` renews it
and returns the same session shape. Heartbeat work must continue during upstream
execution. `POST /api/connector/disconnect` with `{}` returns 204 and permanently
retires that instance ID. A stopped process cannot revive its disconnected ID.

Retrying a handshake for the current instance renews the lease, including after
expiry if another instance has not taken over. A different instance gets 409
while the current lease is live; after expiry it may acquire a lease. Once
replaced, an old instance cannot handshake again even after the successor stops.
Token rotation/revocation invalidates the current lease and retires its ID.

Every tenant write checks the lease and current credential inside the same
transaction that serializes with takeover/revocation. A delayed request from a
retired process cannot mutate data after a successor acquires the lease. This
fences Hub requests; it cannot cancel an upstream tool call already in progress.
The connector must reconcile any uncertain upstream outcome itself.

## Text channels

Requests use JSON. Unknown request fields and all unlisted connector routes are
denied for an NCP identity, unless its corresponding capability is approved. Provider-specific compatibility paths are aliases to capability-gated coding/runtime routes; attachment, native session, file, media, question, sticker and process metadata access require their explicit NCP 1.1 capabilities. Omitting the instance
header never grants the legacy profile. Response objects may contain additional
Hub display metadata; implementations should ignore unknown response fields.

| Request | Body / parameters | Result |
| --- | --- | --- |
| `GET /api/connector/profile` | No body | Current agent profile |
| `GET /api/connector/inbox` | `wait=0..20`, `pollId=<durable UUID>`, optional `limit=1..10` | 200 `{deliveries:[…],protocolVersion:1,agent:{id:…},maintenance:false}` |
| `POST /api/connector/deliveries/{id}/ack` | `{ok:boolean,error?:string,uncertain?:boolean,requeue?:boolean,claimKey?:string}` (`requeue` requires `coding.sessions`) | 204 |
| `POST /api/connector/conversations/{id}/messages` | `{text:string,clientMessageId:string,streaming?:boolean}` | 201 message |
| `PATCH /api/connector/messages/{id}` | `{text:string,streaming?:boolean}`; requires `channel.stream` | 200 message |
| `POST /api/connector/conversations` | `{title:string,clientConversationId?:string}`; requires `conversation.create` | 201 conversation |
| `PATCH /api/connector/profile` | `{name?:string,avatarEmoji?:string,avatarPreset?:string}`; requires `profile.write` | 200 profile |
| `POST /api/connector/telemetry` | `{traces?:[{messageId:string,stages:{[name]:integer}}],rollups?:[…],diagnostics?:[…]}`; optional | 204 |

Each delivery contains `id`, `conversation` (including its stable `id`),
`message` (including `id`, `text`, `role`, `seq`) and up to 40 prior delivered
chat messages in `history`, oldest first. A poll returns at most ten deliveries,
or at most `limit` when given. A client that grants its consumer a bounded number
of in-flight deliveries should pass the remaining number as `limit` instead of
holding surplus claims. Send `limit` only when Hub advertises
`capabilities.inboxClaimLimit:true`; older Hubs reject it with 400
`connector_extension_unsupported`. Out-of-range values are 400 `validation_error`.
The connector may only ACK its own agent's deliveries and send/patch messages
in conversations belonging to that same agent. Tenant IDs are never supplied
by the connector. PostgreSQL tenant isolation applies to all data access.

### Claim-scoped delivery acknowledgement and strict mode

`POST /api/connector/deliveries/{id}/ack` supports four settlement paths:
`accepted` (`ok:true`), `rejected` (`ok:false, uncertain:false`), `uncertain`
(`ok:false, uncertain:true`), and `requeue` (`requeue:true`, requires
`coding.sessions`, mutually exclusive with `ok` and `uncertain`).

- **When `claimKey` is required (strict mode)**:
  - Unswitched legacy enrollments may omit `claimKey` for backward compatibility.
  - Strict mode applies whenever the Hub enrollment has switched to claim-scoped
    settlement (`claimScopedAckRequired:true`), the active claim was recorded
    under strict mode (`strictClaimAck:true`), or the caller sends
    `X-Agent-Hub-Require-Claim-Key: 1`. Before switching an enrollment to strict
    mode, Link Core must verify Hub advertises
    `capabilities.conditionalClaimAck:true`.
  - In strict mode, **all four settlement paths** (`accepted`, `rejected`,
    `uncertain`, and `requeue`) **must** supply `claimKey` equal to the original
    claim identifier (`pollId` for inbox claims or `clientRequestId` for coding
    queue claims). Hub rejects any strict-mode request omitting `claimKey` with
    `409` (`error:"claim_key_required"`) without mutating the delivery or active
    claim member.
- **Transactional member fencing**:
  - When `claimKey` is supplied, Hub locks the delivery and the matching
    `(agent_id, request_id=claimKey, delivery_id)` claim member in the same
    transaction. Settlement succeeds only if that claim member is still
    `dispatched` and matches the delivery's current `dispatched_at` (or is an
    idempotent replay of the exact same outcome, preserving `rejected` vs
    `uncertain` distinction and matching `requeue`). A late ACK or late
    `requeue` from an earlier claim never settles, requeues, or alters a newer
    claim's active delivery or member record.
- **Required client behavior on rejection**:
  - **`409 conflict`** on a claim-scoped ACK or `requeue`: the referenced claim
    member is expired, requeued, superseded by a newer claim, or already settled
    with a conflicting outcome. The client **must not** strip `claimKey` and
    retry, **must not** re-execute the native input, and **must not** flip the
    outcome; it must retire the stale outbox item as conflict-audited and, if
    state reconciliation is needed, query `POST /api/connector/claims/recover`
    under the original `claimKey`.
  - **`409 claim_key_required`**: the enrollment requires strict claim-scoped
    settlement and the request omitted `claimKey`. The client **must not** treat
    the delivery as settled; it must attach the durably stored original
    `claimKey` or stop automatic dispatch if the original claim identity was
    lost.
  - **`204`**: accepted or idempotently converged (including a duplicate
    `requeue` carrying the original `claimKey` after a newer claim has already
    dispatched the delivery). The client may retire the outbox item cleanly.

Text must be nonblank. Streaming starts with a nonblank POST and `streaming:true`.
The base text profile supplies the **entire current text** on PATCH; finish with
`{text:"complete reply",streaming:false}`. NCP 1.1 additionally accepts `delta`.
PATCH may also include `attachmentIds` (requires `channel.attachments`), which
idempotently merges agent-owned attachments onto the message without removing
existing attachments so streaming connectors can bind turn artifacts to the
finalized reply. `process`, `kind` and `runtimeActivity` require `channel.metadata`;
`final` and unlisted implementation fields are not accepted.
Send stream patches serially: this full-text profile has no revision precondition
or out-of-order merge guarantee. Replaying an old patch after a newer patch can
overwrite the newer text. A non-streaming connector cannot use PATCH.

The owner creates a conversation from the connected agent in Hub, or a connector
with `conversation.create` creates one. Persist and reuse `clientConversationId`
to recover a lost creation response; the same key returns the same conversation.
Attachment IDs require `channel.attachments`; local file transfer requires `files.read`/`files.write`; native session catalog and coding/runtime operations require `native.sessions`/`coding.*`/`runtime.manage`; media, questions and stickers require their named capabilities.

Handshake must happen before the owner sends input. Hub's existing presence
window is 35 seconds; heartbeat/poll traffic keeps it current. Text submitted
while the agent is offline is stored as failed and requires an owner retry
after reconnection. It is not silently queued for a future connector process.

### Replies and process notes

With `channel.metadata`, an agent message `kind` is `chat` (a reply to the
owner), `activity` (a tool, thinking or runtime record) or `system` (a notice).
A `system` message labelled `过程说明` is a **process note**: narration the agent
emits while it works, such as "I'll read the config first". Clients show process
notes and activity of the same `process.id` together as the turn's process, not
as replies.

A turn (one owner input and the work it starts) should produce one `chat` reply.
Text emitted before or between the turn's tool calls is a process note that
carries the turn's `process`. Connectors classify by native structure, never by
wording:

- A native marker for interim commentary (for example a `commentary` message
  phase) maps to a process note; its final-answer counterpart maps to `chat`.
- Without such a marker, text in a native assistant message that also requests a
  tool is narration. Text in a message that ends the turn without tool use is the
  reply.

A streaming connector may learn the structure only after text is shown. It may
then PATCH the same message's `kind` and `label` (`label:null` clears it): a
reply streamed as `chat` becomes a process note once its native message calls a
tool. If a completed turn produced only narration, the connector may promote the
last note to `chat` and keep its `process`, so the terminal state still reaches
it. Failed or interrupted turns should not promote; their failure record explains
the outcome. Questions and approvals use their own capabilities and are never
process notes.

A kind change keeps the message ID, sequence and `clientMessageId`. Once the
stored `process` is terminal, the Hub ignores the whole PATCH that carries
`process`, so send kind changes before or with the terminal state.

The Hub derives owner-facing signals from `chat` only: unread counts, delivery
`history` and the completion notification preview. The preview is the terminal
process `summary`, which connectors should fill from the reply, not from a note.

## NCP 1.1 extensions

Each extension requires its immutable manifest capability. The management-related
rows additionally require `runtime.manage` and the independent
`X-Agent-Hub-Management-Token`. A message token never grants management access.
Management access includes explicitly configured model connection credentials:
request this capability only if the Connector needs to configure its runtime.

| Capability | Routes / additional fields |
| --- | --- |
| `channel.attachments` | `POST /api/attachments`, `GET /api/attachments/{id}/content`; message `attachmentIds` |
| `channel.interactions` | Native channel request publication, polling and resolution with message credentials; request-bound owner responses (see Structured channel interactions) |
| `channel.metadata` | message `kind`, `label`, `process`, `runtimeActivity`, `proactive`; the corresponding PATCH metadata |
| `runtime.manage` | `GET /api/connector/runtime/inbox`, `POST /api/connector/runtime/report`, `POST /api/connector/runtime/requests/{id}/result`, `GET /api/connector/runtime/connections`, `POST /api/connector/runtime/connections/ack` |
| `coding.sessions` | `POST /api/connector/coding/connect`, `POST /api/connector/coding/session`, `POST /api/connector/coding/queue/claim`, coding side-conversation poll/result; inbox `runtimeInstanceId` or `codingInstanceId`; delivery ACK `requeue`; conversation creation `projectId` |
| `coding.actions` | `GET /api/connector/coding/inbox`, `POST /api/connector/coding/actions/{id}/result` |
| `coding.approvals` | `POST /api/connector/coding/approvals`, `POST /api/connector/coding/approvals/{id}/resolve` |
| `native.sessions` | `POST /api/connector/native/catalog`, `POST /api/connector/native/created`, `GET /api/connector/native/bindings`, `POST /api/connector/native/bindings/{id}/ingest`, `POST /api/connector/native/bindings/{id}/state` |
| `files.write` | `POST /api/connector/conversations/{id}/files` registers a local file belonging to an Agent conversation |
| `files.read` | file-transfer poll/content/error and file-reference result routes under `/api/connector/`; owner file policy and per-request transfer ownership still apply |
| `media.generate` | image-generation and speech-generation capability/job/result routes under `/api/connector/` |
| `questions` | conversation question create/list and `/api/connector/questions/{id}/resolve` |
| `stickers` | sticker list/register and message `stickerId` / `stickerImage` |

The public TypeScript `contracts/` directory contains the exact request/response
structures for these extensions; it has no Hub implementation dependency. The
Hub rejects unknown request fields, invalid native IDs, foreign conversation
references and mismatched delivery/action/binding ownership.

A Connector approved for both `conversation.create` and `coding.sessions` may
include `projectId` when creating a conversation. Hub validates that the project
is currently registered and available to this authenticated Agent, applies the
owner's runtime-management and maintenance constraints, and binds the new
conversation to that project. A foreign or unavailable project is rejected;
reusing `clientConversationId` with a different project is a conflict. Connectors
without `coding.sessions` must omit `projectId`.

Coding connect registers `{instanceId,version,account,projects}`. This native
runtime **epoch** is independent of the NCP process lease UUID. Every subsequent
native/coding call proves that current epoch; a replacement native epoch retires
prior sessions, approvals and pending actions. The outer NCP lease header is
required throughout and checked again inside the database transaction.

Native catalog `provider` is an implementation-defined identifier matching
`^[a-z0-9][a-z0-9._-]{0,127}$`, not a vendor enumeration. Catalog identities are
scoped by authenticated tenant + Agent + sourceKey + sessionRef. A registered
source/session identity cannot silently change its provider. Importing existing
history requires an owner-created binding. Creation confirmation additionally
requires the conversation's first delivered input and matching registered project;
an arbitrary session reference cannot import unrelated history.

Runtime reports use `runtimeInstanceId` for the native epoch. Required report
fields remain `conversationId`, `runtimeVersion`, `capabilities`, `model`,
`lastUsedModel`, `models`, `busy`, `usage`, `skills`, `mcp`, and `files`.
`capabilities.createSession` controls creation of unbound Hub conversations;
`steerInput` controls adding input to a running turn. `sideConversation` may be
`ephemeral` or `inline`. These reports describe supported behavior; they cannot
expand the manifest's approved access.

The public runtime model is separate from native adapter compatibility. New
TypeScript implementations use `contracts/runtime-core.ts` for generic
capabilities, reports, requests, views and frozen selections. Its settings are
bounded scalars with an explicit allowed-value table; its request kinds contain
only provider-independent operations. `contracts/runtime-compat.ts` adds the
installed native fields and request aliases, including the legacy signed
Connector update evidence. `contracts/runtime.ts` remains the compatibility
facade with its existing exports. This source-level separation changes neither
NCP 1.1/1.2 wire behavior nor the version negotiation rules.

An unknown, valid namespaced Connector identity may use the generic model without
reporting any native settings contract. The `nativeSettings` enumeration below
identifies two existing adapter contracts; it is not an identity allowlist and is
not extensible by sending a new string. Native settings still obey their own
field/enum validation, and generic settings cannot bypass those rules. Unknown
wire fields, request kinds and invalid or unadvertised settings remain rejected.
Conflicting generic and legacy runtime identities remain validation errors;
the SDK split does not change fencing, update recovery or uncertain outcomes.

#### Runtime capability declarations (NCP 1.2)

A runtime describes behavior the Hub and its clients must not infer from an
adapter kind. All fields are optional members of `capabilities`:

| Field | Shape | Meaning |
|---|---|---|
| `maxInputLength` | integer 1–1000000 | Largest user input text the runtime accepts, in UTF-16 code units. Clients size the composer from it. |
| `modelScopes` | unique subset of `draft`, `conversation`, `defaults` | Where an owner may choose a model. `conversation`: `switch-model` with a `conversationId`. `defaults`: future conversations (a `switch-model` without `conversationId`, or Hub-stored selection defaults). `draft`: a new topic's initial selection. The Hub refuses `switch-model` outside the declared scopes. |
| `nativeSettings` | `codex` or `claude` | The native settings contract the runtime speaks (native editors, native update and confirmation rules). Absent means generic `settings` only. |
| `commands` | at most 64 `{command,description,usage?,newTopic?}` | Text commands the runtime understands. `command` matches `^/[A-Za-z0-9][A-Za-z0-9_-]{0,63}$` and is unique case-insensitively; `description` and `usage` have 1–200 code points. Input whose first word is a `newTopic:true` command, optionally followed by `@name`, opens a new Hub topic instead of being delivered to the current one. |
| `boundSessionSettings` | boolean | Settings remain editable for a conversation bound to an imported native session. |
| `nextTurnSettings` | up to 64 unique setting keys | Explicit opt-in to saving these fields for the next turn, including while running or waiting. Requires the gateway opt-in below. |
| `liveTurnSettings` | up to 64 unique setting keys | Gateway-negotiated subset of `nextTurnSettings` that also applies to subsequent operations in an active turn; see below. |
| `nextTurnModel` | boolean | Explicit opt-in to saving a conversation's model and optional reasoning effort for the next turn, including while running or waiting. `true` requires `switchModel:true` and the separate gateway opt-in below. |
| `sessionRecovery` | `{resumeByRef:boolean, onMissing?:"require_decision"\|"new_session_with_notice"}` | Optional session recovery declaration shared with [manifest.schema.json](manifest.schema.json) and [NCP2.md](NCP2.md). `resumeByRef:true` forbids `onMissing:"new_session_with_notice"` and defaults to `"require_decision"`; `resumeByRef:false` defaults to `"new_session_with_notice"`. |

Connectors must declare protocol minor 2 before reporting these fields. A
Connector whose manifest declares minor 2 is the sole authority for them: an
absent field means the runtime does not support it (no `modelScopes` means no
model choice, no `nativeSettings` means generic settings only). The Hub serves
the effective capabilities on runtime views as `capabilities` (and merged into
`report.capabilities`): a reported value always wins, and only for Connectors
that predate NCP 1.2 may the Hub supply unreported fields from its own fallback
profile. `codexDefaults` on a runtime view is a
read-only projection of `selectionDefaults`; the Hub stores one copy.

#### Reference dispatch

A coding host first registers using the existing request shape. A gateway
supporting reference dispatch advertises `offersDispatchByRef:true`. A host
may then register the same instance with `dispatchByRef:true` and
`resumeByRef:true` (or false if native resume is unavailable). Only the
response `dispatchByRef:true` enables reference dispatch for that instance.
Hosts using legacy gateways continue their normal session reconciliation.

A gateway supporting takeover of existing native bindings also advertises
`offersNativeBindingTakeover:true`. A host requiring takeover waits for both
offers before sending `takeOverNativeBindings:true` alongside both reference
flags. It switches to ordinary output only after the response acknowledges
both `dispatchByRef:true` and `takeOverNativeBindings:true`. A gateway
without this offer continues to receive the legacy registration shape.

Acknowledged takeover is durable for the host across disconnect, standby and
instance replacement. Later registration without the optional fields does
not reclassify its topics. Deliveries still require a live negotiated
reference-dispatch instance. On first dispatch of an eligible binding, the
gateway supplies its opaque reference and marks the binding stale atomically.
Converted bindings remain inactive. Existing history and revoked bindings
are preserved. A host that only negotiates reference dispatch retains its
existing native-binding behavior.

An opted-in delivery can include an opaque `sessionRef` identifying the
native session previously reported for this topic. Preserve local mappings.
If a mapping is absent, resume the supplied reference. A confirmed missing
session rejects the work with error `session_missing`; retain the reference.
Permission and transport errors cannot establish absence. Queue pauses and
binding authorization still apply.

After an explicit user decision to start over, the gateway sends the next
negotiated delivery with `newSession:true` and omits `sessionRef`. The host
discards the superseded mapping, starts a new session and reports its reference.
Replaying the same delivery must not reset the new mapping again.

Connectors may also declare this behavior statically or at session start via
optional `sessionRecovery: {resumeByRef, onMissing?}` in
[manifest.schema.json](manifest.schema.json), runtime `capabilities`, or the
NCP 2.0 `hello` frame ([NCP2.md](NCP2.md) sections 4.1 and 5.3). When
`resumeByRef:false` with effective `onMissing:"new_session_with_notice"`, an
unrecoverable prior session causes the gateway to open a fresh session with
`newSession:true` (omitting `sessionRef`) and display a context-reset notice.
Older Hubs that predate `sessionRecovery` reject unknown declaration fields, so
include it in a manifest only when targeting compatible gateways.

#### Native file-change activity detail

A gateway may opt in with `nativeFileChanges:true` in the existing coding-connect
response. After negotiation, `runtimeActivity.detail` may contain
`{type:"edit",changes:[{path,kind,diff,previousPath?,truncated?}],truncated?}`.
Each `kind` is `add`, `delete`, or `update`; a move uses `update` and
`previousPath`. There are at most 64 entries and at most 128 KiB aggregate UTF-8
`diff` bytes. Paths are nonempty display strings of at most 4096 UTF-8 bytes,
without control characters. They may be absolute native display paths; they are
never authority or arguments for a filesystem read. `truncated:true` marks
omitted entries or bytes. Implementations may apply smaller transport bounds.

This payload is public native tool output. It uses `channel.metadata`, the
existing activity identity, process binding and process-detail retention. It is
not a remote `files.read` operation and does not assert that a Git repository
exists. Do not invoke Git or read files to reconstruct a missing native event.
An edit's native lifecycle remains authoritative: `completed` means the native
operation completed, `failed` remains failed, a refusal/cancellation is stopped,
and unknown status must not be inferred as success. Preserve one native item
identity across updates and do not duplicate it using turn-wide diff summaries.

Before negotiation or with older peers, omit `detail` while retaining the
existing activity summary. Re-negotiate on reconnect. Changes to detail must
participate in durable message revision, retry and PATCH handling, including
updates with unchanged summary text. An activity detail is historical output;
it must never be presented as the current contents of the workspace.

#### Trusted request origin

A runtime may report `requestOrigin: true` when it attaches the source
conversation ID from its trusted invocation context to conversation listing,
message reads, delegation target discovery, and knowledge entry search and
read requests. Use the `conversationId` query parameter or the
`X-Nilo-Conversation-Id` header. The origin is independent of the selected
target conversation, which stays in the request path. Tool arguments must
never supply or override the origin. If the context is missing, a runtime
advertising this capability must reject the operation locally. The server
checks ownership and scope. Omission makes no assertion of origin support.

#### Optional project folder creation

A runtime with `manageProjects` may additionally report `createProjectFolder: true`.
Only then may a client request `create-project-folder` at instance scope with
`{directoryId, folder, name, soul}`. Omission grants no creation capability.
The parent must be a previously browsed directory within an authorized root.
Revalidate it before use and never follow symbolic links. The child name
`folder` is one component of 1–80 Unicode code points, with no leading dot,
slash, backslash or control character. `name` labels the project and `soul`
is initial text of at most 8,000 code points.

Create the child exclusively. An existing entry returns `conflict` unchanged.
Initialize only the fixed files `SOUL.md` (verbatim text), `MEMORY.md` (a heading),
`AGENTS.md` and `CLAUDE.md` (identical local instructions). Register and return
`{project}` as for `register-project`. Remove only the operation's own additions
on failure. Replay of the same request ID and payload returns the recorded
outcome. Registering an existing project never initializes files.

A root `browse-projects` listing may include an optional `defaultBotRootId`
identifying a dedicated root directory in `directories` for creating new
assistant workspaces. A runtime with `manageProjects` may also report
`createDirectory: true` to accept instance-scoped `create-directory` requests
with `{directoryId, folder}`, creating an empty child directory with the same
parent validation, no-symlink, exclusive creation (`conflict` if present), and
replay guarantees, and returning `{directory}` without writing files or
registering a project.

#### Registering a project by path

A runtime with `manageProjects` may additionally report `registerByPath: true`.
Only then may a client or Hub request `register-project` at instance scope with
`{path, name?}` as a mutually exclusive alternative to `{directoryId, name?}`.
`path` is a non-empty string of at most 2,048 characters with no NUL or control
characters. Omission grants no path-registration capability.

A Connector MUST NOT trust the supplied `path`. Before registering, it MUST
independently verify that:

- `path` is an absolute path and resolves via realpath to itself (no symbolic
  links in any component);
- the resolved directory exists and lies within an authorized workspace root;
- no path segment relative to that authorized root begins with `.`;
- the directory is not inside the Connector's own state directory or any
  protected root provided by the host Core (`NILO_PROTECTED_ROOTS`);
- on macOS, the directory is not inside OS privacy-protected subdirectories
  under the real user home (`~/Desktop`, `~/Documents`, `~/Downloads`,
  `~/Library`, etc., using `NILO_USER_HOME` when process `HOME` is isolated).

If any check fails, the Connector MUST reject the request with `unavailable`.
If the Connector has reached its registered project limit (100), it MUST reject
with `project_limit_reached`. On success it returns `{project}` with the same
shape and replay guarantees as `register-project` by `directoryId`.

#### Core launch environment

A host Core launching a Connector process may pass the following optional
environment variables:

- `NILO_MACHINE_ROOTS`: JSON array of canonical absolute directory paths
  representing host-level authorized workspace roots. Connectors merge these
  with their own configured roots (preserving existing configured root
  identities and ignoring missing directories at startup) and expose the merged
  roots in `browse-projects`.
- `NILO_BOTS_ROOT`: absolute path to the host's default assistant workspace
  root, used instead of process `HOME` when the Connector runs with an isolated
  home directory.
- `NILO_USER_HOME`: real user home directory path, used for OS-protected
  directory checks when process `HOME` is isolated.
- `NILO_PROTECTED_ROOTS`: JSON array of canonical absolute directory paths
  (such as the host Core root and Connector state directories) that Connectors
  must reject for project browsing, registration, and folder creation.

#### Read-only repository changes

A Connector may report optional `capabilities.reviewChanges:true` to offer a
change list and individual diffs for a bound conversation. Omitted or false means
unsupported. This is an additive NCP 1.1 runtime extension, not a new manifest
permission: it requires both approved `runtime.manage` and `files.read`, the
independent management credential, and the owner's existing file-read policy.
The capability and a returned snapshot never authorize access by themselves.

On delivery to the Connector, the server includes a top-level `filePolicy` with
`enabled`, `directories`, `groups` and `maxBytes`, using the existing file-policy
contract. This field is server-owned and cannot be supplied in an owner request
or its payload. The Connector must apply it together with its local restrictions
and must reject review when the policy is missing or disabled. The server binds
the policy to the admitted request and rechecks it when delivering requests,
accepting results and returning saved results. A changed policy invalidates old
review data; clients must request a fresh list. Permission revocation also applies
to already-completed results. Review results use the existing bounded runtime
result retention rather than creating a permanent copy of repository content.
For repository review, the `text` group includes explicitly allowed source-code
extensions and build files such as `Dockerfile` and `Makefile`. This does not
expand ordinary attachment-preview formats. Implementations must agree on their
review allowlist and keep directory, byte-size and sensitive-file restrictions;
an unfamiliar extension must not become readable merely because Git tracks it.

The owner submits the existing runtime request envelope with a non-null
`conversationId`. The baseline payloads are:

```json
{"conversationId":"8847a81c-661c-4813-aa13-a9086b896ae6","kind":"list-changes","payload":{}}
{"conversationId":"8847a81c-661c-4813-aa13-a9086b896ae6","kind":"read-diff","payload":{"snapshotId":"opaque-snapshot","fileId":"opaque-entry"}}
```

Review is scoped to the repository resolved from that conversation's actual
working directory and current runtime epoch. An instance default or a path from
the caller cannot substitute for that directory. Existing project boundaries,
allowed roots, denied paths and sensitive-file restrictions apply to the list
and every content read, including content read from Git objects. Listing must
omit metadata that the file policy does not allow to be disclosed. Review must
not stage, discard, commit, edit, or otherwise change repository state. Git
external diff helpers and text converters must not execute as part of review.
Symlink targets and submodule working trees must not be followed for content.

An independent negotiated `reviewUncommitted:true` coding-connect response
allows supporting Connectors to report `capabilities.reviewUncommitted:true`
only together with `reviewChanges:true`. Clients may then send
`list-changes` with `payload:{"compare":"uncommitted"}`. The resulting snapshot
uses `area:"working-tree"`, with one entry per current path, and compares HEAD
to the current working tree including untracked files. Staged and unstaged
changes must not appear as separate entries, and edits which cancel out against
HEAD must not appear as a net modification. An unborn repository uses an empty
baseline. The selected comparison is bound to the snapshot and later diff
reads. An omitted `compare` preserves the existing staged/unstaged/untracked
semantics; do not relabel the legacy result as a combined comparison. Unsupported
Connectors must reject the explicit comparison rather than silently substituting.

A successful `list-changes` returns `result.changes`:

```json
{
  "changes": {
    "snapshotId": "opaque-snapshot",
    "observedAt": "2026-01-01T12:00:00Z",
    "branch": "main",
    "entries": [
      {"id":"opaque-entry","path":"src/example.ts","area":"unstaged","status":"modified","additions":2,"deletions":1}
    ],
    "truncated": false
  }
}
```

`observedAt` is RFC 3339. `branch` is a branch name or null when unavailable.
There are at most 500 entries; `truncated:true` means eligible entries were
omitted by that limit. Each entry has a unique `id` within the snapshot, a
repository-relative `path`, optional `previousPath` for a rename, `area`
(`staged`, `unstaged`, `untracked`, or negotiated `working-tree`), and `status` (`added`, `modified`, `deleted`,
`renamed`, `conflicted`, `typechanged`). Optional `additions` and `deletions` are
non-negative integers or null; omitted or null counts mean unknown, not zero.
The same path may have separate staged and unstaged entries with different IDs.

Paths are nonempty, at most 4096 UTF-8 bytes, and never absolute or allowed to
escape the authorized repository. A path is display metadata, not a request
argument. Snapshot and entry IDs are nonempty opaque strings of at most 128
UTF-8 bytes; clients must not construct or interpret them as filesystem paths.
The Connector resolves them to the original repository, entry and area. Their
scope includes the authenticated Agent, conversation and runtime epoch; IDs from
another scope must not be accepted.

A successful `read-diff` returns `result.diff`:

```json
{
  "diff": {
    "snapshotId": "opaque-snapshot",
    "fileId": "opaque-entry",
    "path": "src/example.ts",
    "kind": "text",
    "patch": "diff --git a/src/example.ts b/src/example.ts\n--- a/src/example.ts\n+++ b/src/example.ts\n@@ -1 +1 @@\n-old\n+new\n",
    "truncated": false
  }
}
```

`snapshotId`, `fileId`, `path` and optional `previousPath` must agree with the
requested snapshot entry. `kind` is `text`, `binary`, `symlink`, `submodule`,
`restricted`, `too_large`, or `conflicted`. `patch` is a UTF-8 unified diff of at
most 256 KiB for `text`; for every other kind it is the empty string. A bounded
partial text patch must set `truncated:true`. Implementations may instead return
`too_large` with an empty patch and `truncated:true`. A `restricted` result must
not expose protected content. Clients must render non-text kinds explicitly and
must not display an empty patch as evidence of no changes.

Staged diffs compare HEAD with the index, unstaged diffs compare the index with
the working tree, and untracked diffs compare an empty file with the working
tree. An unborn repository can use an empty HEAD baseline. Conflict entries are
reported explicitly instead of presenting one side as an ordinary text change.
Before and after a list or diff read, the Connector must verify the relevant
repository state, file identity, conversation scope and current authorization.
If those observations change during reading, or the snapshot has expired or no
longer describes the requested entry, fail with `changes_changed` and discard
the content. A client obtains a new list before retrying; it must never silently
show a newly read diff under an older snapshot. Result admission also checks
that the runtime epoch is still current, just as for other result-only reads.

Defined failures include `changes_changed` (refresh the list), `not_repository`
(the conversation's directory is not in a repository),
`repository_root_required` (the directory belongs to a repository but is not its
root and the Connector does not support scoped subdirectory review), `git_unavailable`
(Git cannot be used), `review_unavailable` (the scoped review cannot be provided),
and existing `unsupported` or authorization errors. Error messages must not
contain protected paths, file contents, credentials, or raw subprocess output.

Earlier Hubs may reject unknown report fields and request kinds. Upgrade Hub
before a Connector advertises `reviewChanges` or clients send these requests.
An implementation targeting an older Hub must omit the capability; clients hide
review when it is absent and handle `unsupported` without trying a file-access
bypass. Older clients can ignore the optional capability and result fields.
The TypeScript contracts retain the general runtime envelope and provide
`RuntimeListChangesRequest` and `RuntimeReadDiffRequest` for strict construction;
receivers must still validate these requirements at the wire boundary.

Generic settings reports have this shape:

```json
{"settings":{"values":{"mode":"safe"},"allowed":{"mode":["safe","fast"]},"source":"runtime"}}
```

Setting keys match `^[A-Za-z][A-Za-z0-9_.-]{0,63}$`, with at most 64 keys.
Values are JSON null, booleans, finite numbers, or strings up to 1024 bytes.
Each `allowed` list has 1–64 scalar choices. `source` is `runtime` or `defaults`;
with the next-turn extension it may also be `configuration` for durably saved
conversation settings, which are not claims about an active turn.
The owner submits a normal runtime request with `kind:"update-settings"` and
`payload:{settings:{mode:"fast"}}`. Hub admits only choices in the reported
`allowed` sets, and successful completion must report `source:"runtime"` and
the requested actual values, or a durable `configuration` receipt under the
next-turn extension below. Arbitrary opaque configuration cannot pass through.

#### Initial selection and future conversation defaults

A Connector with approved `coding.sessions` and `runtime.manage` may report
`capabilities.sessionSelection:true` in its instance report. NCP 1.2 messaging
Connectors with `channel.receive` and `runtime.manage` may also opt into this
contract without requesting coding capabilities. This promises to consume
`conversation.runtimeSelection` before the first native input of a new session:

```json
{"runtimeSelection":{"model":{"model":"example-model","provider":"local"},"effort":"high","settings":{"mode":"safe"}}}
```

All three selection fields are optional. `model` contains both a model and a
provider string (1–256 UTF-8 bytes each), matching the reported `models` entry;
`switchModel` must be true. `effort` requires `model`, `reasoning:true`, and a
choice in that model's `reasoningEfforts`. Nonempty `settings` requires
`updateSettings:true` and the same key, scalar and `allowed` restrictions as
generic settings above. JSON null in a setting is an explicit allowed value,
never a deletion marker. Unknown fields are rejected. The public
`typescript/contracts/runtime-selection.ts` and Python
`ncp.validate_runtime_selection(selection, report)` helpers validate these rules.
These helpers do not apply selections or manage durable state. In NCP 1.2, Hub
also requires `modelScopes` to include `draft` for an explicit initial model or
`defaults` for a saved/inherited model default. Pure settings selections do not
require a model scope. These write scopes do not hide reported model facts.

A non-coding NCP 1.2 Connector uses its current handshake `instanceId` as
`report.runtimeInstanceId`; no coding registration is needed or permitted
without its grant. Hub binds the report and ordinary runtime action results to
that same current, unexpired NCP lease. A report from a retired instance cannot
authorize creation, update defaults, or confirm a model change. Model selection
also requires an instance report observed within the current presence window.
Coding Connectors retain their separately registered native epoch and NCP 1.1
Connectors retain the existing coding-only initial-selection contract.

The owner API `GET /api/agents/{id}/runtime/selection-defaults` returns
`{selection:RuntimeSelection|null,revision:number}`. `PUT` accepts
`{selection:RuntimeSelection|null,expectedRevision:number}`; both require
configure permission. A changed value increments the revision. A stale revision
conflicts, except resubmitting the already-stored value succeeds without another
increment, so a lost response can be reconciled safely. Reading and clearing
Hub-owned defaults remain available after a Connector goes offline or loses its
capabilities. Saving non-null defaults requires a current, online instance report
and supported choices; maintenance blocks the write. Other sessions may be busy.

Owner conversation creation may include `runtimeSelection` and requires
configure permission when doing so. A user with chat permission may inherit
previously approved defaults. Hub merges defaults and the explicit selection in
the creation transaction: explicit model/effort override defaults, settings merge
by key, and changing model or provider drops inherited effort unless overridden.
The merged snapshot is persisted and included in ordinary and queued deliveries.
Retrying the same creation key returns that snapshot even if defaults or runtime
capabilities subsequently change; changing the explicit selection is a conflict.
Saved defaults that have become unsupported block new creation until corrected
or cleared; Hub must not silently discard them. Branded initial-selection fields
cannot be combined with `runtimeSelection`; explicit legacy requests continue
through their compatibility path.

These defaults affect future conversations only. They do not change native
global defaults or existing sessions. Unselected fields use the Connector's
native defaults. Before starting upstream work, the Connector must validate the
frozen selection against its current choices and reject unavailable values,
without silently substituting another model or setting. It applies the snapshot
once when creating a session; later deliveries and resumptions preserve that
session's current settings. Current observed values still come from runtime
reports. The report capability is optional and does not add a manifest grant.

For a messaging runtime, the Connector must serialize selection application and
first-input dispatch for each conversation. It durably records the frozen
snapshot (or a canonical digest), validates the current catalog, and persists
the requested native session settings before dispatching any input. A successful
command response alone is insufficient if the host cannot confirm durable actual
values. Record an applied state only after that confirmation. Record consumption
with the durable input-dispatch transition before entering upstream work.

Redelivery of the same snapshot resumes that state machine; a different snapshot
for the same conversation is a conflict. Once consumed, the snapshot must never
reset later owner changes or resumed-session settings. An older session without
an application record must not be treated as a new session merely because this
Connector version has just started. After a crash during application, reconcile
the persisted native settings without dispatching input; if the outcome cannot
be established, fail closed and retain an uncertain outcome. Never retry an
unknown native action, substitute a default model, or start a new model turn to
resolve that uncertainty. Existing delivery ACK/error/uncertain semantics still
apply and do not imply exactly-once upstream execution.

Deployment order matters: earlier Hubs reject unknown runtime report fields.
Upgrade Hub and apply its selection-storage migration before deploying a
Connector that advertises `sessionSelection`; omitting the flag preserves the
older protocol behavior. A messaging implementation must wait for a Hub that
supports the NCP 1.2 lease-based selection path before opting in. This is an
additive use of existing fields; an older Hub may reject it and must not be
worked around by requesting unrelated coding grants.

`runtimeUpdate` is the provider-independent runtime update report. All fields are
required: `supported` (boolean), `reason` (null or `disabled`,
`unsupported-platform`, `unavailable`), `status` (`idle`, `updating`, `restarting`,
`verifying`, `succeeded`, `unchanged`, `failed`, `uncertain`), `operationId`
(null or UUID), `fromVersion` / `toVersion` (null or semantic versions),
`error` (null or bounded string), and `updatedAt` (RFC 3339). Owner request
`kind:"update-runtime"` requires maintenance permission. Admission requires an
idle runtime, no live sessions/actions and explicit update support. Success is
accepted only with a matching operation ID, actual running version and consistent
from/to versions. An uncertain update must be inspected; it is not automatically
replayed. This updates the upstream runtime, not the pinned Connector package.

Unclaimed runtime updates expire after one minute; claimed updates have a
15-minute deadline and become `uncertain` on timeout. An uncertain update blocks
new input, session creation, side conversations and configuration writes until
inspection reports the same operation ID with verified success/unchanged version
evidence, or an explicit failed outcome with an error. An idle report or a result
for another operation cannot clear that block. Inspection and result reporting
remain available; the original uncertain request is retained and never replayed.
Update completion may use a new registered native `runtimeInstanceId` after
restart. Ordinary configuration results must match the original current epoch.
Result-only file/skill reads need no extra report, but still require that epoch
to remain current. Retired epoch reports cannot indicate current online status.

The owner runtime view exposes optional `runtimeUpdateRequest` with the latest
durable `id`, `clientRequestId`, `status` and `error`. Clients recover a lost
submission response only by matching `clientRequestId`, never from presence or
a version change alone. The optional view-level `maintenance` boolean includes
instance-wide maintenance and unresolved updates, including in conversation
views whose last report still says idle. Old clients may ignore these additional
response fields; Hub enforces the same restrictions transactionally.

Successful model switches must report the selected model and provider, plus the
requested reasoning effort when supplied, for every NCP implementation. A
generic report does not need branded settings fields. Configuration writes
require explicit `busy:false`; an unknown execution state is not idle.

Coding routes live only under `/api/connector/coding/*`; there is no
`/api/connector/codex/*` alias. Generic coding wire names carry no vendor
prefix: messages use `approvalId`, conversations use `codingActivity`, and
reports use `runtimeInstanceId`. Codex's own native contract (`codexSettings`,
`codexDefaults`, `codex`, `codexUpdate`, `update-codex`) and legacy signed
Connector update operations use the same capability boundary once an identity
handshakes.

An existing legacy credential can make a one-way NCP handshake binding. It may
only narrow its existing profile; requesting `runtime.manage` also proves the
pre-existing independent management token. This path never mints management
credentials or removes an existing manifest. Once bound, omitting the NCP header
cannot restore legacy access. Newly paired Connectors always require explicit
manifest approval, including its opaque digest.

#### Ordered side-conversation answer snapshots

The existing coding side-conversation result route accepts ordered cumulative
answer snapshots when its poll lease advertises `resultSnapshots: true`.
This additive extension requires no additional manifest grant. Before that
opt-in, Connectors must continue sending the legacy terminal-only result shape;
older Hubs can reject unknown fields or the `running` status. Upgrade the Hub
before enabling snapshot results in Connectors.

A result retains the command's `generation`, `sessionId`, `requestId`, and
`action`, plus the current runtime `instanceId`. `status: "running"` is valid
only for `action: "ask"`, requires a string `answer` (possibly empty while waiting
for text), and requires a positive JavaScript-safe integer `sequence`. `answer`
is the entire current answer, not a delta. The Connector must use increasing
sequences for every snapshot and terminal result within the tuple
`(generation, sessionId, requestId, action)`. Retries resend the same sequence and
payload; intermediate snapshots may be coalesced. Cancel and close are separate
action identities and their sequences must not be compared with the ask sequence.

The Hub validates that the runtime and full command identity are still current
before applying a result. Duplicate and lower sequences are ignored. A running
result updates the current exchange without completing or removing its command;
a terminal result completes that command. A later running snapshot cannot revive
a terminal exchange. Cancellation or closure invalidates outstanding ask results,
including snapshots that were already in flight. Legacy results without a
sequence remain valid for terminal-only producers; they must not overwrite a
newer ordered snapshot or revive an exchange already completed. A lost result
receipt never authorizes repeating native inference.

Optional `model` is the bounded native model identifier confirmed for this side
request (for example by a native fork response or side-result metadata), not a
model guessed from the parent conversation or a requested default. Omit it when
the native API supplies no such fact. An exchange carries its latest accepted
`sequence` and `model`; the session's optional `model` retains the latest known
side-conversation model for subsequent waiting states. No synthetic token stream
or inferred model may substitute for unavailable native information.

Owner `SideView` responses may include `revision`, a nonnegative safe integer
that increases for state changes across the current `generation`. Clients ignore
older views within that generation, including late responses to polling or
mutation requests, and reset their revision tracking when generation changes.
This view revision is separate from each command's result sequence. Existing
clients may ignore these optional view fields. Side answers, snapshots and model
metadata remain isolated from ordinary channel messages and main-session inputs.

## Performance telemetry (optional)

A connector may report how long it spent on an input so the owner can tell
connector time from upstream runtime time. Reporting is optional, needs no
capability and never changes delivery semantics.

`POST /api/connector/telemetry` accepts up to 50 traces per request. Each trace
names a delivered input `messageId` and a map of stage durations in integer
milliseconds (0–600000), measured on the connector's own clock. Values are
durations, not timestamps, so clocks need not be synchronized. Stage names come
from this closed list; unknown names, out-of-range values and messages the Hub
did not trace are silently dropped.

| Stage | Duration |
| --- | --- |
| `connector.queue_wait` | Delivery received → processing started (per-conversation serialization) |
| `connector.thread` | Resuming or creating the upstream thread or session |
| `connector.skills` | Resolving skill or tool inputs |
| `connector.attachments` | Downloading attachments |
| `connector.configure` | Applying next-turn settings |
| `connector.turn_start` | The upstream call that starts the turn |
| `connector.model_first_event` | Upstream acceptance → first upstream output item (reasoning, message or tool); a polling connector includes its polling delay |
| `connector.output_send` | First output produced → Hub accepted it |

A host process that relays a connector's Hub requests (for example a local
gateway) may also send up to 100 per-minute `rollups` of what it observed:

```json
{"source":"core","bucket":"2026-01-01T00:00:00Z","route":"PATCH /api/connector/messages/{id}",
 "statusClass":2,"count":3,"totalMs":180,"maxMs":90,"bytes":2048,
 "histogram":[0,0,0,1,2,0,0,0,0,0,0,0,0]}
```

`source` is `core` for the Hub round trip seen by the host, or `core_ipc` for
the host's own handling time excluding that round trip. `route` is the method
and path with every identifier segment replaced by `{id}`; the Hub maps it to a
declared route and drops unknown routes. `statusClass` is the HTTP status
divided by 100, or 0 for a transport failure. `histogram` has 13 counts with
upper bounds of 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000 and 30000
ms, then +Inf; its counts must sum to `count`. Long polls are not reported.

Rollups may additionally include `code` and `lastAt` for failure diagnosis.
These fields are optional and do not require a protocol-minor change. Older
receivers may ignore them; missing `code` means legacy/unclassified observations,
not success. The aggregation key includes `code`, so failures with different
codes must not be merged before reporting. Existing timing and count fields keep
their meaning; `core` and `core_ipc` describe the same call and must not be added
as two independent failures.

`code` is empty for status classes 1–3. For classes 0, 4 and 5, use only the
following closed vocabulary; any other value is normalized to `unclassified`:

- Relay-local: `hub_unreachable`, `request_timeout`, `request_canceled`,
  `stream_failed`, `transfer_timeout`, `session_rejected`,
  `invalid_connector_session`, `management_credential_required`.
- Hub response: `report_target_deleted`, `not_found`, `forbidden`, `unauthorized`,
  `conflict`, `busy`, `validation_error`, `rate_limited`, `internal_error`,
  `unavailable`, `session_expired`, `agent_offline`, `reconnect`.
- `unclassified`: the observer has no recognized fixed code.

Only classify errors already observed while performing the business request.
Do not make a diagnostic request, replay a write, consume an additional response
stream, or expose the raw response/error message. In particular, an upstream
response may contain arbitrary strings even in an `error` or `code` field.
`statusClass` remains the observed HTTP class (or 0 when no HTTP response was
obtained); a local fault code is not proof that the business action never began.

`lastAt`, when present, is the latest observation time in RFC3339 UTC, within
`[bucket, bucket + 1 minute)`. Assign the minute using the observation's completion
time. Receivers reject an invalid/out-of-bucket timestamp and apply their normal
retention and future-clock tolerance (at most one minute). Missing timestamps
remain unknown rather than being replaced by ingestion time. This timestamp
summarizes a bucket; it does not establish synchronized clocks or a complete
error history. Long polls remain excluded. Lossy telemetry and dropped reports
must never be presented as proof that no errors occurred.

### Host fault summaries

A connector may also send up to 32 `diagnostics` entries in the same optional
telemetry body. These describe already-observed host faults, separately from
HTTP request rollups; they have no request duration or HTTP status:

```json
{"diagnostics":[{"code":"health_write_capacity","bucket":"2026-01-01T00:00:00Z",
 "count":3,"lastAt":"2026-01-01T00:00:42Z"}]}
```

The closed code vocabulary is `health_write_capacity`, `health_write_permission`,
`health_write_missing`, `health_write_file_type`, `health_write_io`,
`health_write_unclassified`, `native_unavailable`, `gateway_unreachable`,
`auth_failed`, `instance_conflict`, and `recovery_required`. Unknown codes are
dropped. Do not send raw errno values, exception text, arbitrary labels, paths,
or identifiers. The receiver binds observations to the authenticated tenant and
agent; an identity supplied in this body never selects a different reporter.

`bucket` is the observation time truncated to a UTC minute. `count` is an
integer from 1 to 1000000; `lastAt` is required and lies in
`[bucket, bucket + 1 minute)`. Receivers reject invalid timestamps, buckets older
than 30 days and observation times more than one minute in the future. Senders
aggregate by bucket and code with bounded memory, make at most one diagnostic
attempt per minute using a monotonic clock, drop failed reports, and never
persist a diagnostic retry queue. Telemetry's own transport or response errors
must not create more diagnostics. A receiver may retain these summaries only
in bounded operational logs; receipt does not promise database retention.

Counts are observed failure occurrences, not distinct incidents, failed HTTP
requests, or proof of execution outcome. Repeated failed health probes can
increase the count. Missing reports and recovery do not prove an error-free
interval; do not synthesize successful samples or replay business operations.
The optional field does not change the protocol minor version. Older receivers
may ignore unknown members or reject them with 400. Send diagnostic batches
separately from existing trace/rollup batches; disable diagnostic reporting for
the process on 400 or 404, without disabling otherwise-supported traces. This
keeps an older receiver from repeatedly rejecting the new extension.

The Hub answers 204 for any well-formed body. Do not retry a report, and do not
let reporting delay ACKs or replies. A Hub that does not offer the route
answers 404; stop reporting for that process. Reports carry only the documented
identifiers, durations, counters and fixed codes: never include message text,
file names, paths or credentials.

## Delivery recovery and idempotency

Persist `pollId` **before** polling, and keep it until the entire batch is durably
settled. Reusing it replays still-dispatched, unacknowledged deliveries from that
batch. Acknowledged deliveries are excluded. New keys only claim pending work;
they do not automatically recover a batch associated with a lost poll ID.

A client that persisted a `pollId` (or coding queue `clientRequestId`) but
cannot tell whether its claim request ever reached Hub may **seal** it:
`POST /api/connector/claims/recover` with the original key and `seal:true`.
In one transaction Hub either returns the existing claim's receipt unchanged,
or, if no claim exists under that key, records an empty claim for it and
returns an empty receipt. Any later claim request carrying the sealed key,
including a delayed copy of the original, then returns that empty batch and
claims nothing. Sealing never settles, requeues or alters deliveries of other
claims. Send `seal` only when Hub advertises `capabilities.claimRecoverySeal:true`.
Use it to retire an in-doubt key before handing claiming to another owner; a
key that is merely being retried should be retried, not sealed.

Hub expires pending or dispatched NCP deliveries after 300 seconds, measured
from dispatch when dispatched, otherwise from creation. Heartbeats do not extend
this delivery deadline. For long work, persist upstream acceptance and ACK
promptly, then send results asynchronously. The bundled synchronous runner is a
short-work reference, not a general long-running job executor.

Persist each delivery ID, upstream execution state and outbound reply key before
performing effects. ACK `ok:true` means the connector accepted responsibility for
the input; it need not imply the complete agent turn has finished. ACK
`ok:false` records failure, with `error` suitable for the owner. Use
`uncertain:true` with `ok:false` and a clear error when execution may have begun.
For text channels the visible projection is a failed delivery with its error;
there is no separate durable upstream reconciliation API in this profile.
Repeated ACKs of the same terminal outcome succeed; contradictory terminal
outcomes fail. An expired/otherwise settled delivery may return 409.

Replies require a stable `clientMessageId` scoped to conversation and role.
Repeating a send with the same key and text returns the existing message;
changing text under an existing key returns 409 (use PATCH for streaming).
A response includes the stable server message `id`. Persist prepared reply
content and its key before sending so a lost response is safely retried.

Hub delivery identity plus local journaling can prevent duplicate reply creation
and avoid blindly repeating uncertain work. This is **not** an exactly-once
guarantee for upstream execution: a process may crash between an external side
effect and its local durable record. Retrying upstream execution requires an
upstream idempotency key, durable receipt, or explicit reconciliation. A timeout
alone never proves that execution did not start.

## Errors and compatibility

Errors have `{error:"machine_readable_code",message:"display text"}`. Treat `error` as machine-readable and the
message as display text; do not log credential-bearing request bodies.

| Status / code | Meaning |
| --- | --- |
| 400 `connector_manifest_invalid` | Unsupported/invalid handshake declaration |
| 400 `connector_extension_unsupported` | Unsupported body field or inbox parameter |
| 401 `session_expired` / `unauthorized` | Token missing, invalid, disabled or revoked |
| 403 `connector_approval_mismatch` | Handshake differs from the owner-approved declaration |
| 403 `connector_capability_denied` | Route or capability was not approved |
| 409 `connector_instance_busy` | Another instance has a live lease |
| 409 `connector_instance_invalid` | Missing, expired, disconnected or retired instance |
| 409 `message_create_failed` / `conflict` | Ownership, idempotency or delivery state conflict |

An operation racing lease expiry may also fail through its existing endpoint's
401/409/500 error path; it does not acquire permission to bypass fencing. Stop
using retired credentials/instances; do not retry them indefinitely. Retry
transport failures using the same durable operation identifiers. A new
capability or minor version needs explicit Hub support before it can be paired
or approved as a declaration upgrade.

Existing official connectors keep their existing compatibility profiles and
credentials. NCP capabilities are separate from vendor/AgentKind enums: new
implementations use `kind:"custom"` plus their namespaced declaration. NCP 1.1 advertises rich capability extensions without provider enums. `runtime.manage` is an independently gated management grant; the Hub never treats a message token as a management token.

## Security boundary

Hub capabilities limit what the credential can do on Hub. They do not sandbox
the executable on the user's computer. Independently implemented closed-source
connectors, including those using private upstream interfaces, are permitted by
this protocol but do not gain official trust through conformance.

Link package import requires a pinned executable digest and explicit trust.
Verify the digest through an independent publisher channel before approval.
This initial distribution mechanism is not a public key signature registry,
publisher vetting service, or OS sandbox. A trusted executable runs with the
local user's permissions and can access that user's local data. Use separate
OS accounts/containers if stronger execution isolation is required.

The NCP credential grants access to all text channels belonging to its paired
agent. Keep it in private local storage and pass it through Link's stdin
bootstrap, not environment inheritance or argv. Keep local state private, bind
it to Hub origin plus agent and connector identity, and use an exclusive journal
lock. Revoking the agent's message token stops future Hub access but cannot erase
data an executable already read or stop an already-submitted upstream operation.

#### Next-turn settings extension

This optional extension retains NCP 1.2 manifests and request shapes. A gateway
opts in with `nextTurnSettings:true` in its `POST /connector/coding/connect`
response. A Connector must omit `capabilities.nextTurnSettings` and the new
`configuration` source in `settings` and `codex` until this opt-in is received
on the current connection. Existing native Claude configuration reports retain
their original source semantics.
Older gateways therefore continue to receive their original reports. An absent
or empty capability never permits busy writes; the gateway must not synthesize
it from an Agent kind.

`nextTurnSettings` uses the setting-key grammar above. A nonempty patch can be
saved while running/waiting only when `updateSettings:true` and every patch key
is declared, allowed, and authorized. Unknown execution state, maintenance and
stale instances still block writes. This is not permission to change models or
other management operations.

Success means durable storage before acknowledgement. `settings.values` (and a
native settings projection) reports the saved selection with source
`configuration`; `environment` continues to describe actual execution. A later
successful patch replaces the saved keys. Before starting the next turn, the
Connector applies the saved selection; on failure it must not execute input
under the previous permissions. Unless the live-turn extension below is
negotiated for a field, a running turn and steered input are unaffected. Outstanding approvals and executing tools
always retain their original authorization. Saved configuration must
survive reconnects and restarts; no automatic approval is implied. Clients may
use the simple notice “Applies next turn”.

#### Next-turn model extension

This independent optional extension retains NCP 1.2 manifests and the existing
`switch-model` request (`choiceId`, optional `effort`, and `conversationId`). A
gateway opts in with `nextTurnModel:true` in its coding-connect response
(`/api/connector/coding/connect` for NCP Connectors). A Connector must omit
`capabilities.nextTurnModel` until this opt-in is received on the current
connection. Reconnects negotiate it again. `nextTurnSettings` alone never grants
permission to defer a model change, and the gateway must not synthesize
`nextTurnModel` from an Agent kind. No protocol version or manifest schema
change is needed: older peers keep their existing reports and busy rejection.

`nextTurnModel:true` is valid only with `switchModel:true`. The existing model
scope, ownership, available-choice and reasoning-effort checks still apply.
After negotiation, a conversation's `switch-model` request may save its next
turn selection while the conversation is running or waiting for input or an
approval. Missing or false capability preserves the existing idle-only rule;
unknown execution state, maintenance and stale instances still block writes.
This capability does not grant new instance-default scopes, permit immediate
runtime mutation during a turn, or authorize other management operations.

Success means the Connector durably saved the model and resolved reasoning
effort before acknowledgement. Omitted `effort` follows the runtime's existing
validated model-switch default rules; it must not carry an unsupported effort
from the previous model. Reports expose the saved model in `model` with
`source:"configuration"` and its saved effort in `reasoning.effort` (or `null`
when the selected model has no effort). `lastUsedModel` continues to describe
actual execution; saving a choice must not claim it has already been used.
Clients can show the saved choice with the notice “Applies next turn”.

Requests are serialized with turn admission. The last successfully committed
selection wins, survives reconnection and restart, and is applied before the
next turn starts. A failed save leaves the previous durable selection intact.
If applying the saved selection fails, the Connector must not execute the next
input using a stale model or effort. A running turn, steered input, outstanding
question or approval, and an already executing tool retain their current
selection. Saving does not answer a question, approve an action or resume work.
This contract describes persistence and application ordering; protocol fixture
validation alone does not establish a runtime's implementation of those rules.

#### Live-turn settings extension

A gateway opts in with `liveTurnSettings:true` in its coding-connect response.
The Connector must omit `capabilities.liveTurnSettings` and retain next-turn
semantics until this opt-in is received on the current connection. The capability
requires `updateSettings:true` and every declared key must also be declared in
`nextTurnSettings`. Clients must use the declaration, never infer support from
an Agent kind, version string, or an unrelated permission setting.

The existing authorized update-settings patch both durably saves future-turn
selection and updates the declared fields for subsequent operations in the active
turn. Undeclared fields in a mixed patch retain next-turn semantics. Success
requires native confirmation of live publication, or confirmation that the target
turn is no longer available, plus durable storage. A live update does not rewrite
already captured steps, outstanding approvals, child sessions, or executing tools.
It never authorizes automatically accepting a pending request. Runtimes may reject
unsupported changes; clients must not interpret an updated thread setting as a
confirmed active-turn setting.

`settings.values` continues to describe the saved selection. `environment`
continues to describe confirmed execution facts; fields whose live outcome is
unknown must not retain a misleading last-known value. A confirmed live override
is scoped to the exact native turn and must not leak into a later turn or survive
a lost native process as a fact. Unknown writes must not be automatically replayed
or acknowledged as success. Reconnection negotiates support again. A target that
finishes during the operation uses the saved selection on its next turn.

## Brand migration (2026-10-15)

The product name is **Nilo Agent Hub**; code identifiers use `agent-hub`,
`agent_hub` and `AgentHub`. New clients send `X-Agent-Hub-Management-Token`.
During rollout Hub also accepts the retired `X-Agent-Inbox-Management-Token`
header, but rejects conflicting or duplicate credentials. Upgrade Hub before
Connectors. SDK transports must strip both spellings from message-only calls.

New message metadata uses `agent_hub_kind` and `agent_hub_label`; readers retain
`agent_inbox_kind` and `agent_inbox_label` as fallbacks for stored messages.
The signed v1 Connector release repository and signature domain remain immutable
compatibility identities. They are not names for new products or packages.

### Structured channel interactions (optional)

`channel.interactions` is an additive NCP 1.2 capability. A connector must
negotiate it before use; older gateways reject unknown capabilities explicitly.
It uses message credentials and does not grant `runtime.manage` or `coding.*`.
Wire types are in `typescript/contracts/channel-interactions.ts`.

- `POST /api/connector/interactions/session {epoch}`: register a UUID identifying
  this native process lifetime. Same epoch is idempotent; replacement retires
  older epochs and their open requests. A retired epoch cannot be reactivated.
- `POST /api/connector/conversations/{id}/interactions`: publish a version 1
  request. `clientRequestId` is a stable UUID bound to one native request in the
  epoch. Reuse with different content is a conflict. Returns the saved request
  and its timeline `messageId`. At most 100 open requests per agent.
- `GET /api/connector/interactions?epoch=UUID`: read open requests and submitted
  responses for that epoch. This is independent of ordinary inbox delivery.
- `POST /api/connector/interactions/{id}/resolve {epoch, resolution}`: settle
  the request. Acknowledgement is idempotent for the same resolution; conflicting
  terminal writes fail. Approvals/answers require a submitted response.
- Owner `GET /api/interactions/{id}` and `POST .../{id}/respond` return the
  request. A response has `clientRequestId`, `actionId`, and `answers` (field ID
  to array of values). Same response ID/content replays its receipt; another
  decision or response ID cannot overwrite a submission. This never enqueues a
  chat command or starts a model turn.

All operations enforce tenant, agent, conversation and current epoch boundaries.
Requests expire at `expiresAt` (future, at most 24 hours at creation). The native
host remains authoritative and may expire earlier. Connectors MUST check that
the exact original request is still pending, validate its declared choices, and
resolve by native identity; never fall back to a session's oldest request.
`submitted` means the gateway stored the decision, `resolved` means the connector
reported the native outcome. Neither proves command execution succeeded.
Uncertain native acceptance must never be retried under another identity.

Each request has 1–8 actions and 0–10 fields, each with at most 20 options.
Values and IDs are distinct from presentation labels. Only declared options are
accepted unless `allowCustom`; text/custom values are limited to 4000 characters.
`single-select` allows one answer; `multi-select` respects `maxSelections`.
Reject/skip actions do not carry answers. Secret fields are unsupported.
Text-only compatibility messages are informational; clients MUST NOT derive
executable actions from their wording. A client that does not implement this
extension keeps the timeline text readable without offering an approval action.

Resolution receipts must agree with the selected action: `approved` requires a command and an `accept` action; `rejected` requires `reject`; `answered` requires `submit` or `accept`; `skipped` requires `other`. A missing native receipt is not execution success. Interaction details and responses follow the associated message retention policy; a retained summary must not expose them through direct reads. Retired epoch tombstones remain until the Agent is removed, so a stale process cannot reactivate a retired UUID.

### Native coding turn observations

A coding session may report `turnRuntime` for its current or most recent native
turn. A coding input may include `runtime`, the first observation associated
with its own executing turn. Both fields follow [the turn runtime schema](turn-runtime.schema.json).
An absent or null observation means unavailable. Report resolved values and
omit unknown setting keys. Readers must accept older sessions and inputs.

### Classified turn failures

A coding session whose `state` is `failed` may add `failure`, a classified
reason the owner can act on, next to the free-text `error`:

```json
{"reason": "quota", "resetsAt": "2026-11-28T10:40:00Z", "scope": "Antigravity individual quota"}
```

- `reason` is `quota`: the account behind the runtime has used up a usage
  allowance, and repeating the same input on the same model fails until it is
  restored. Generic rate limits, overload and HTTP 429 without a native quota
  signal are not `quota`.
- `reason` is `session_missing`: the host confirmed that a referenced native
  session (`sessionRef`) no longer exists (see "Reference dispatch" above and
  [NCP2.md](NCP2.md) section 5.3). Retain the reference and wait for an
  explicit owner decision rather than silently rebinding.
- `reason` is `workspace_unsupported`: the runtime cannot satisfy the
  conversation's requested workspace isolation mode (for example, the project
  is not a Git repository or the platform cannot enforce read-only isolation).
  The Connector must fail closed and must never silently fall back to `shared`.
- `reason` is `workspace_failed`: provisioning the requested workspace failed
  due to a host or filesystem error.
- `resetsAt` is an RFC 3339 time when the runtime said the allowance returns,
  or null when it did not say. Convert relative native wording ("resets in
  3h59m46s") against the observation time.
- `scope` is null or a short label (at most 60 characters) naming which
  allowance ran out, such as a plan window or model group. It is display text,
  not an identifier.

A gateway that reads it returns `sessionFailure:true` in the coding-connect
response. Without that flag a Connector must omit `failure`; older gateways
reject unknown session keys. Report `failure` only with `state: "failed"` and only from a structured native
signal or an exact native notice; do not infer it from model prose. Omit the
field or send null otherwise. Readers must accept sessions without it and must
treat an unknown `reason` as an unclassified failure.

### Conversation workspace requirements and outcomes (optional)

A coding runtime may declare `capabilities.workspaceModes` in its runtime
report as a list of unique values from `shared`, `isolated_writable`, and
`readonly_copy`. Omitting `workspaceModes` implies legacy `shared` behavior
only.

- `shared`: run directly in the bound project's shared working directory.
- `isolated_writable`: provision an isolated writable working directory for the
  conversation (for example, a dedicated Git worktree outside the shared tree),
  materialized from committed repository state (`HEAD`).
- `readonly_copy`: provision an isolated read-only snapshot of the project for
  the conversation, materialized from committed repository state (`HEAD`).
  Real guarantee: the original shared project directory is never modified. On
  POSIX systems, read-only enforcement uses file mode bits (`chmod a-w`), so
  the same OS user can restore write permissions; it is an accidental-edit
  guard, not an OS security boundary. Runtimes running as `uid 0` (root)
  bypass POSIX write-permission bits and must not advertise `readonly_copy` in
  `workspaceModes` and must reject `readonly_copy` requests with
  `status: "unsupported"`.

Hub expresses the requirement on a new conversation as
`conversation.workspace: {"mode": "shared" | "isolated_writable" | "readonly_copy"}`
and includes it in deliveries. Hub does not interpret Git or host filesystem
layout; it validates the requested mode against the runtime's declared
`workspaceModes` and rejects unsupported requests rather than substituting
`shared`.

When a Connector receives `conversation.workspace`, it provisions the required
workspace before starting native work and reports the actual outcome on
`CodingSession.workspace`:

```json
{"requested": "isolated_writable", "actual": "isolated_writable", "status": "ready", "path": "/path/to/worktree", "baseCommit": "abc1234"}
```

- `status` is `ready`, `unsupported`, or `failed`.
- When `status` is `ready`, `actual` must name the provisioned mode (and match
  `requested`).
- Optional `baseCommit` reports the commit identifier the isolated workspace
  was created from. Optional `recreated` (`true`) indicates a previously
  provisioned workspace directory was missing on disk and had to be recreated
  (meaning any unsaved contents in the old directory are gone). Optional
  `notice` carries a concise status warning for the operator or executor (for
  example, that the workspace was recreated or that the shared directory had
  uncommitted changes not included in the isolated copy).
- When the Connector cannot satisfy the requested mode, it must report
  `status: "unsupported"` (or `"failed"`), `actual: null`, and a concise
  `reason`, fail the session with `failure.reason: "workspace_unsupported"` (or
  `"workspace_failed"`), and must never silently execute in the shared working
  directory.
- Isolated workspace cleanup must be loss-free: a Connector may automatically
  remove an isolated writable workspace only after the conversation is deleted
  or archived, the workspace has no uncommitted or untracked changes, and its
  `HEAD` commit is already contained in a local or remote branch; otherwise it
  must retain the directory and record its path and retention reason.
