# Nilo Connector Protocol 2.0 (draft)

Status: **draft, normative once tagged `v2.0.0`**. NCP 2 replaces the
NCP 1.x `hub-http-v1` transport. NCP 2 does not keep NCP 1.x compatibility:
a Hub that serves NCP 2 does not serve `/api/connector/*`, and an NCP 2
host does not call it. Manifest, declaration, approval and pairing rules in
`SPEC.md` (sections "Declaration and approval" and "Pairing") still apply
unchanged. Every other section of `SPEC.md` is superseded by this document.

The words MUST, MUST NOT, SHOULD and MAY are used as in RFC 2119.

## 1. Goals

1. **Idle costs nothing.** A connected host with no work and no state change
   sends only keepalives. Keepalives are never persisted.
2. **Push, not poll.** Work, configuration and cancellation are pushed. A
   host never polls for work.
3. **Exactly-once effect through at-least-once delivery.** Delivery may
   repeat. The `claimKey` ledger on the host makes execution happen once, and
   a result that cannot be proven becomes `unknown`, never a guess.
4. **Typed frames, not tunnelled HTTP.** Every frame has one meaning. Reads
   are answered from memory or a read transaction; only writes are durable.
5. **One vocabulary at two hops.** The frames a connector exchanges with a
   local Core (Local Transport, section 10) are the same frames Core
   exchanges with the Hub (Hub Stream, sections 3–9). A connector that runs
   without Core speaks Hub Stream directly as a single-agent host.
6. **Minimal pointer and work-item contract, not session mirroring.** The Hub
   holds only agent identity and capability declarations, opaque topic pointers
   (`sessionRef`, reported by the host and never fabricated or rewritten by the
   Hub), work-item state, and user-facing messages and artifacts. Full native
   session histories, session catalogs, and raw tool details remain on the host
   and are queried on demand (section 8.3). On reconnect, a host reconciles
   only `unsettled` work items rather than re-uploading session or catalog
   mirrors.

## 2. Roles and terms

| Term | Meaning |
|---|---|
| **Hub** | The server. Owns durable state, approval and policy. |
| **Host** | The process holding the Hub Stream: a Link Core (many agents) or a standalone connector (one agent). |
| **Connector** | The adapter for one agent family. Behind Core it speaks Local Transport. |
| **Agent** | An approved enrollment. Identified by `agentId`. |
| **Session** | One Hub Stream connection, identified by `sessionId` and fenced by `sessionEpoch`. |
| **Work item** | A unit the host must execute and settle: a message delivery, a control action, a runtime request, and so on. |
| **Claim key** | Hub-issued opaque token naming one execution attempt of one work item. |
| **Topic pointer (`sessionRef`)** | Opaque native session reference reported by the host for a Hub conversation. The Hub passes it back on work offers and never generates, parses, or rewrites it. |

## 3. Transport

### 3.1 Envelope

Every frame in both directions is one JSON object:

```json
{"v":2,"type":"work.offer","seq":42,"ack":17,"agentId":"<uuid>","ts":1764935465123,"payload":{}}
```

| Field | Rule |
|---|---|
| `v` | Always `2`. |
| `type` | One of the types in this document. Unknown types MUST be answered with `error{code:"unknown_type"}` and otherwise ignored. |
| `seq` | Per-direction, per-session, strictly increasing from 1. Receivers drop frames with a `seq` they already processed. |
| `ack` | Highest contiguous `seq` the sender has processed from the other direction. A frame rejected permanently (section 3.4) counts as processed. Senders MAY discard their own frames at or below the peer's `ack`. |
| `agentId` | Present when the frame concerns one agent. |
| `ts` | Sender clock, milliseconds. Informational only; never used for ordering. |

A frame MUST NOT exceed 1 MiB (1,048,576 bytes). Count the UTF-8 bytes of
the JSON object as sent, from the opening `{` through the closing `}`,
including escapes and internal whitespace. Exclude the batch wrapper and
SSE framing. Senders SHOULD keep frames under 512 KiB.
Files and attachments travel over the separate HTTPS transfer
endpoints (section 8.4), never inline.

### 3.2 Hub Stream over HTTPS

NCP 2.0 defines one binding. The envelope is transport-independent so a
WebSocket binding can be added later without changing any frame.

- **Downstream:** `GET /api/v2/machine/stream`, `Accept: text/event-stream`.
  Each SSE event carries one frame in `data:`, and the SSE `id` equals the
  frame `seq`. The Hub sends an SSE comment every 20 s.
- **Upstream:** `POST /api/v2/machine/up` with body `{"frames":[…]}`. The host
  batches frames for at most 100 ms. The response is `{"ack":<n>}`, the
  highest upstream `seq` processed, plus any frames the Hub chose to return
  inline under `"frames"`. A host MUST keep at most one upstream POST in
  flight per session, so upstream order equals `seq` order.
- **Authentication:** `Authorization: Bearer <machine credential>` on both
  requests. Credentials MUST NOT appear in URLs, query strings or frames.
- **Session header:** the upstream POST that carries `hello` has no session
  header, and the Hub returns `welcome` inline in that POST's `"frames"`.
  Every later request of the session, the stream `GET` and every upstream
  `POST` including an empty keepalive, MUST carry
  `X-Nilo-Session: <sessionId>`. A host's processes share one machine
  credential, so the header is what tells an old session from the current
  one. A request whose session is not current is answered with HTTP 409 and
  `{"error":{"code":"stale_session"}}`. None of its frames are applied.

Reconnect uses `Last-Event-ID: <last downstream seq>` and the same
`sessionId`. If the Hub still holds the session, it replays unacknowledged
downstream frames. Otherwise it answers with `session.reset` and the host
starts again at `hello` (section 4).

### 3.3 Keepalive and liveness

- The Hub sends an SSE comment every 20 s.
- The host sends an empty upstream POST (`{"frames":[]}`) if it has sent
  nothing for 30 s.
- Either side treats 45 s of silence as a dead session.
- **Liveness is never written to durable storage.** The Hub MAY record
  connect and disconnect transitions, and MAY record `last_seen_at` at most
  once every 15 minutes per host.

### 3.4 Upstream outbox

No single frame may hold up the frames behind it. The Hub processes an
upstream batch in `seq` order, and each frame ends in one of three ways:

| Outcome | Codes | Hub | Host |
|---|---|---|---|
| Applied | | Included in `ack`. | Drops the frame. |
| Rejected permanently | `unknown_type`, `bad_frame`, `too_large`, `agent_unavailable`; for a rich `message.commit` also the codes in section 8.1 | Counts the frame as processed, includes it in `ack`, returns `error{code, refSeq}` inline and goes on with the next frame. | Drops the frame and records the reason locally. It MUST NOT resend the same frame. |
| Deferred | `rate_limited`, `unavailable` | Stops at this frame. `ack` is the frame's `seq` minus one. Returns `error{code, refSeq, retryAfterMs}` inline. | Resends from this frame after `retryAfterMs`. |

A whole-batch HTTP 429 is a deferral of the first frame; the host waits for
`Retry-After`.

If a permanently rejected frame was a `work.receipt` or `work.settle`, its
ledger entry stays. It is listed in `unsettled` at the next `hello`, and
reconcile decides it.

**The outbox belongs to one session.** When a session ends, because of
`stale_session`, `session.reset`, a dead connection or a new `hello`, the host
discards every frame of that session it has not seen acknowledged. Nothing
durable is lost:

- receipts and settles are rebuilt from the ledger, through `unsettled` and
  the reconcile verdicts (section 4.2);
- `message.commit` and write `op.call` frames are sent again under the new
  session with the same idempotency keys (`(messageId, revision)` and
  `idempotencyKey`). The host keeps them in durable storage keyed by those
  keys, apart from the outbox, until the Hub acknowledges them;
- `state.set`, `draft.delta` and `telemetry` are dropped. The new session
  starts from current values.

A frame from an old session therefore never reaches, or waits in front of,
a frame of the new one.

## 4. Session

### 4.1 `hello` (host → Hub, first upstream frame)

```json
{"type":"hello","payload":{
  "hostId":"<core or standalone agent id>","hostKind":"core|standalone",
  "hostVersion":"2.0.0","hostGeneration":"<uuid per process start>",
  "rpcMethods":["directories.browse","runtime.poll"],
  "agents":[{
    "agentId":"<uuid>","instanceId":"<uuid per connector process>",
    "declaration":{"schemaVersion":1,"id":"org.example.echo","name":"Example Echo","version":"1.0.0","protocol":{"major":1,"minor":4},"capabilities":["channel.receive","channel.send"]},
    "ready":true,
    "claimScopedAck":true,
    "workKinds":["coding.action","approval.resolve","runtime.request"],
    "sessionRecovery":{"resumeByRef":true,"onMissing":"require_decision"},
    "config":{"capabilities":7,"bindings":42,"runtime_connections":3},
    "credits":{"delivery":8,"control":16,"runtime":8,"interaction":8},
    "unsettled":[{"workId":"<uuid>","claimKey":"…","state":"received|running|done","outcome":"…?"}]
  }]
}}
```

`rpcMethods` (optional string array) lists the Hub → host RPC methods
(section 8.3) this host answers during the session. The Hub MUST only invoke
methods listed here; unknown method names are ignored.

`workKinds` (optional string array per agent, also accepted in `agent.attach`)
lists the control, runtime, or interaction work kinds (section 5.1) the host
accepts for this agent in addition to the default delivery kinds
`["chat.message","coding.turn"]`. Credit on `control`, `runtime`, or
`interaction` alone does NOT authorize dispatching those kinds: the Hub MUST
NOT offer a non-delivery work kind that the agent did not declare in
`workKinds`. Unknown work kind names MUST be ignored.

`claimScopedAck` (optional boolean per agent, also accepted in `agent.attach`)
requests that the Hub persist the claim-scoped settlement policy for this agent
in the admission transaction, so the host does not need standalone presence
proofs to maintain takeover confirmation.

`unsettled` lists every ledger entry the host has not seen settled. It
replaces NCP 1.x `claims/recover`. On reconnect, the host reconciles only its
`unsettled` work items and config versions; it MUST NOT bulk-upload native
session mirrors, catalogs, or historical transcripts during or after `hello`.

**Session recovery capability (`sessionRecovery`, optional).** Each agent entry
in `hello` (and `agent.attach`) MAY declare `sessionRecovery` using the same
schema defined in `manifest.schema.json` and `RuntimeCapabilities`:

```json
{"resumeByRef": true, "onMissing": "require_decision"}
```

| Field | Rule |
|---|---|
| `resumeByRef` | Required boolean. `true` means the agent can resume an existing native session from an opaque `sessionRef` supplied by the Hub. `false` means reference-based native resume is unavailable. |
| `onMissing` | Optional enum: `"require_decision"` or `"new_session_with_notice"`. When `resumeByRef` is `true`, `onMissing` MUST NOT be `"new_session_with_notice"` (if omitted, defaults to `"require_decision"`). When `resumeByRef` is `false`, `onMissing` defaults to `"new_session_with_notice"`, and MAY explicitly declare `"require_decision"`. |

- When effective `onMissing` is `"require_decision"` (always required when
  `resumeByRef:true`), a confirmed missing session returns permanent error
  `session_missing` (section 5.3); the host and Hub retain the existing
  `sessionRef`, never silently rebind the topic, and wait for an explicit owner
  decision to start a new session or cancel.
- When `resumeByRef:false` with effective `onMissing:"new_session_with_notice"`,
  the gateway knows the agent cannot resume a prior native session by reference.
  When the prior session is unrecoverable (for example after a host restart or
  session eviction), the gateway automatically opens a fresh session by sending
  `newSession:true` (omitting `sessionRef`) and shows an explicit context-reset
  notice to the user so prior context loss is visible rather than silent.
- `sessionRecovery` is a behavioral declaration, not a permission grant: it
  never grants `native.sessions`, `coding.sessions`, or any other manifest
  capability. Unknown keys or invalid combinations (such as `resumeByRef:true`
  with `onMissing:"new_session_with_notice"`) MUST be rejected.
- If `declaration.sessionRecovery` is present in the approved manifest, a
  `hello` / `agent.attach` `sessionRecovery` MUST NOT escalate beyond it (for
  example claiming `resumeByRef:true` when the declaration sets
  `resumeByRef:false`); mismatches refuse that agent with
  `code:"approval_mismatch"`. If `hello` omits `sessionRecovery`, the Hub uses
  `declaration.sessionRecovery` when present, and otherwise keeps legacy
  compatibility behavior for existing manifests and hosts.

**Each agent carries its complete running declaration.** `declaration` is
the declaration of the package that is actually running, in the same form as
in `SPEC.md`. The Hub validates it and applies the rules of "Declaration and
approval" and "Declaration upgrades" exactly as for an NCP 1.x handshake: it
must match the current or the approved candidate declaration, and the
agent's work is limited to the capabilities of the one it matched. Because the
host sends the whole declaration, the Hub needs no history of earlier
packages, and a package rolled back to its previous approved declaration is
recognised directly. The declaration's `protocol` field keeps its meaning
from `SPEC.md`: moving a host to the NCP 2 transport does not change it and
needs no new pairing or approval. The Hub computes any digest it needs from the
declaration it received. It never compares a digest computed by the host.

An agent whose declaration does not match is refused on its own, in
`welcome.agents`, with `accepted:false` and `code:"approval_mismatch"`.
Other agents in the same `hello` are unaffected. A version-only change that
cannot be stored yet because the agent has work in flight is refused with
`code:"busy"`, and the host retries with `agent.attach` later.

**Host identity comes from the credential.** The Hub identifies the host by
the credential that authenticated the request: one machine credential names
exactly one Core, and a standalone pairing credential names exactly one
agent. `hostId` is the host's own local identifier. The Hub records it for
diagnostics, but MUST NOT use it to authenticate, to choose the session or
to fence. A host that is reinstalled and paired again gets a new credential
and is therefore a new host. Several Cores on one computer each hold their
own credential and never take over each other.

### 4.2 `welcome` (Hub → host)

```json
{"type":"welcome","payload":{
  "sessionId":"<uuid>","sessionEpoch":9,"maxFrameBytes":1048576,
  "features":["uploads.v2","presence.session","runtime.poll","commit.rich.v1","runtime.report.quiet","op.read.v1","op.report.v1"],
  "agents":[{"agentId":"<uuid>","accepted":true,"claimScopedAck":true,"workKinds":["coding.action","approval.resolve","runtime.request"]},
            {"agentId":"<uuid>","accepted":false,"code":"token_revoked"}],
  "reconcile":[{"workId":"<uuid>","claimKey":"…","verdict":"continue|cancel|settled|permit"}]
}}
```

`features` (optional string array) lists negotiated optional Hub capabilities
for this session. Hosts MUST ignore unknown feature names and fall back when a
feature is absent. Standard feature names:

| Feature | Meaning |
|---|---|
| `ops.ext.v1` | Hub accepts sticker and media writes, including a non-streaming message with a sticker image reference (section 8.2). |
| `capability.resolve.v2` | Trusted hosts can resolve a capability resource over a separate HTTPS request (section 8.4). |
| `uploads.v2` | Hub accepts streamed attachment uploads at `POST /api/v2/machine/uploads` (section 8.4). |
| `presence.session` | Active session plus `state.set ready` maintains agent liveness without periodic presence proofs (section 7). |
| `runtime.poll` | Hub wakes the host on demand via `rpc.call runtime.poll` for non-pushed runtime requests, allowing slow fallback polling instead of frequent control polls. |
| `runtime.report.quiet` | Hub retains unchanged runtime reports across minutes so the host suppresses identical reports until state changes or the refresh interval elapses. |
| `commit.rich.v1` | Hub accepts rich fields and detailed refusal codes on `message.commit` (section 8.1). |
| `interactive.state.v1` | Supports scoped interactive state reads and publications (section 8.2). |
| `op.read.v1` | Hub answers unrecorded read `op.call` operations (section 8.2). |
| `op.report.v1` | Hub answers unrecorded state-report `op.call` operations (section 8.2). |

In each accepted entry of `welcome.agents` (and in `agent.attached`), the Hub
echoes `workKinds` (omitted when no non-delivery kinds were negotiated) and
`claimScopedAck: true` (when the Hub saved the policy). Hosts MUST NOT disable
legacy control polling until the Hub echoes the corresponding `workKinds`.

`reconcile` verdicts:

| Verdict | Host action |
|---|---|
| `continue` | The item is still owned by this host. Keep executing, then settle. |
| `permit` | The item was `received` but not started under an old epoch. It MAY now start under the new epoch. |
| `cancel` | Stop if possible, do not start, settle `failed{reason:"cancelled"}`. |
| `settled` | The Hub already has the result. Drop the ledger entry. |

### 4.3 Takeover and fencing

A new `hello` authenticated by the same host credential (section 4.1)
increments `sessionEpoch` and ends the previous session. Frames that arrive on an older session MUST be rejected
with `error{code:"stale_session"}`. An older session cannot receive offers,
settle work or write data. Agent-level takeover (a new `instanceId`) follows
the same rule per agent.

### 4.4 Agent changes during a session

`agent.attach` (with the same per-agent object as in `hello`, including
`workKinds`, `claimScopedAck`, and `unsettled`) and `agent.detach{agentId}` add
or remove agents without a new session. The Hub answers
`agent.attached{agentId, accepted, code?, workKinds?, claimScopedAck?, reconcile}`.

`reconcile` holds the verdicts (section 4.2) for that agent's `unsettled`
entries, exactly as `welcome.reconcile` would, and is `[]` when the list is
empty. A `permit` verdict authorizes the item under the current
`sessionEpoch`. An agent that comes back after a crash usually has unsettled
entries, and other agents may already hold the session. So the host MUST NOT
refuse to attach an agent because it has unsettled entries, and MUST NOT end
the session just to reconcile one agent.

## 5. Work

### 5.1 Work kinds

| `kind` | Replaces (NCP 1.x) | Channel |
|---|---|---|
| `chat.message` | `GET /inbox`, `POST /deliveries/{id}/ack` | `delivery` |
| `coding.turn` | `GET /coding/inbox`, `POST /coding/queue/claim`, `GET /codex/inbox` | `delivery` |
| `coding.action` | coding/codex action delivery, `POST /coding/actions/{id}/result` | `control` |
| `side.request` | `GET /coding/side-conversations`, `POST /coding/side-conversations/result` | `control` |
| `runtime.request` | `GET /runtime/inbox`, `POST /runtime/requests/{id}/result` | `runtime` |
| `file.transfer` | `GET /file-transfers`, `POST /file-transfers/{id}/content\|error` | `runtime` |
| `file.reference` | `POST /file-references/{id}/result` | `runtime` |
| `interaction.resolve` | `GET /interactions`, `POST /interactions/{id}/resolve` | `interaction` |
| `question.answer` | answers to questions a connector asked | `interaction` |
| `approval.resolve` | `POST /coding/approvals/{id}/resolve` decisions travelling to the host | `control` |
| `runtime.connection` | `GET /runtime/connections`, `POST /runtime/connections/ack` when a change needs host action | `runtime` |
| `management.command` | `POST /api/machine/command-result` commands | `control` |

A new kind is added by a minor version. For non-delivery kinds (`control`,
`runtime`, `interaction`), the Hub MUST only offer kinds the host declared in
`workKinds` (section 4.1); positive channel credit alone MUST NOT cause an
undeclared kind to be offered. A host that receives an unsupported kind
MUST settle it `failed{reason:"unsupported_kind"}` (or reject the receipt with
`code:"unsupported_kind"`); it MUST NOT claim success.

**What settling means.** A work item ends when the host has done what the
item asks, not when everything it leads to has finished.

- `chat.message` and `coding.turn` ask the host to hand an input to the
  agent. They settle `completed` once the agent's runtime has durably
  accepted the input. The reply is not part of the item: it travels as its
  own `message.commit` frames, with their own idempotency keys, and the turn's
  progress travels as `activity` state (section 7). A host MUST NOT hold the
  item open until the turn ends. A long turn would keep the item's credit,
  and new messages for the same agent, including ones meant to steer the
  running turn, could not be offered.
- The other kinds are requests with an answer, for example
  `runtime.request`, `file.transfer` or `coding.action`. They settle with that
  answer in `result`.
- If the host crashed after starting the item and cannot tell whether the
  runtime accepted the input, the item is `unknown` (section 5.3).

### 5.2 States

```
queued ──offer──► offered ──receipt──► received ──start──► running ──settle──► completed | failed | unknown
   ▲                 │ offer deadline passes, no receipt
   └─────────────────┘ (re-offer with the SAME claimKey to the same host)
```

`cancelled` and `expired` are terminal states the Hub can reach from
`queued` or `offered`. From `received` and `running`, cancellation is a
request (`work.cancel`), and the host settles.

### 5.3 Frames

**`work.offer`** (Hub → host)

```json
{"type":"work.offer","agentId":"…","payload":{
  "workId":"<uuid>","claimKey":"<opaque>","kind":"chat.message","channel":"delivery",
  "conversationId":"<uuid>?","offerDeadline":"2026-12-05T12:05:00Z",
  "permitEpoch":9,"digest":"sha256:…","data":{}}}
```

- The Hub sends an offer only while the host has credit on that channel for
  that agent (section 5.4).
- `permitEpoch` is the session epoch the offer was issued under. It is the
  execution permit: the host MAY start the item only while its current
  session epoch equals `permitEpoch`. After a reconnect, starting an item that
  is still `received` needs a `permit` verdict (section 4.2).
- `digest` covers `kind` and `data`. The host stores it and echoes it.
- For reference-dispatched work items (such as `chat.message` and
  `coding.turn`), `data` MAY carry either the topic's opaque `sessionRef`
  previously reported by the host, or `newSession:true` (omitting `sessionRef`)
  when explicitly starting a fresh native session. `sessionRef` and
  `newSession:true` are mutually exclusive. The Hub MUST pass `sessionRef`
  unchanged and MUST NOT generate, parse, or rewrite it.

**`work.receipt`** (host → Hub)

```json
{"type":"work.receipt","agentId":"…","payload":{"workId":"…","claimKey":"…","digest":"sha256:…","outcome":"received|rejected","code":"…?"}}
```

The host MUST write `(workId, claimKey, digest, state=received)` to durable
local storage **before** sending `received`. A socket read is not a receipt.
Behind Core, Core MUST NOT send `received` until the connector has
acknowledged the push on Local Transport (section 10). `rejected` is for
items the host can never accept (`unsupported_kind`, `agent_unavailable`,
`digest_mismatch`, `session_missing`); a rejected item becomes `failed` and is
never automatically re-offered.

**`work.start`** (host → Hub, optional but RECOMMENDED)

Tells the Hub that execution has begun, so devices can show it as running.
The host MUST record "started" locally before calling an external system.

**`work.settle`** (host → Hub)

```json
{"type":"work.settle","agentId":"…","payload":{
  "workId":"…","claimKey":"…","outcome":"completed|failed|unknown",
  "code":"…?","reason":"…?","requeue":false,"safeToRetry":false,
  "resultDigest":"sha256:…?","result":{}}}
```

- The host MUST persist the outcome and its evidence before sending.
- `code`, `requeue`, and `safeToRetry` are optional fields for `outcome:"failed"`
  that classify whether the work was declined before any upstream execution:
  - `code` is a machine-readable failure or decline code (such as `requeue`,
    `session_busy`, `background_busy`, or `session_missing`), separate from
    human-readable `reason`.
  - `requeue: true` states that the host declined the item before starting
    external work and asks the Hub to re-queue or retry it under Hub policy.
  - `safeToRetry` explicitly states whether automatic retry is safe: `true`
    asserts no upstream side effect started; `false` vetoes automatic re-queue
    or retry even when `requeue`, `code`, or `reason` would otherwise appear
    retryable.
  - Hosts MUST NOT set `requeue: true` or `safeToRetry: true` once upstream
    execution may have started; use `outcome:"unknown"` instead.
- `unknown` means the host started an external call and cannot prove whether
  it took effect (for example the process crashed between the call and its
  record, and the upstream has no idempotent lookup). **A host MUST NOT
  retry an `unknown` item by itself, and the Hub MUST NOT re-offer it.** It
  stays visible as "needs verification" until a person decides.
- The Hub applies the settle atomically with the business result (for example
  the reply message) and answers `work.settled{workId, claimKey, status}`:

| `status` | Meaning |
|---|---|
| `ok` | Recorded. Drop the ledger entry. |
| `duplicate` | Already recorded with the same `claimKey` and the same settlement content (see below). Drop the ledger entry. |
| `fenced` | The item now belongs to a newer claim. Drop the ledger entry; the result was not applied. |
| `conflict` | Same `claimKey`, different settlement content. The Hub quarantines it as `unknown`. |

If `work.settled` is lost, the host resends the same `work.settle`; the
response is `duplicate`.

**Duplicate or conflict is decided by content, not by digest.** The
settlement content is `outcome`, `reason` and `result`. Two settles for one
`claimKey` are the same when these three are equal as JSON values: object
key order and whitespace do not matter, and an absent `reason` equals an
absent `reason`. `resultDigest` is optional and informational. The Hub MUST
NOT use it to decide: equal content with different or missing digests is
`duplicate`, and different content with equal digests is `conflict`. Hosts
in different languages serialize JSON differently, so a host-computed
digest is not a reliable identity. The Hub MAY keep only its own hash of the
decoded content instead of the content itself.

**`work.cancel`** (Hub → host): asks the host to stop `workId`. The host
settles with `failed{reason:"cancelled"}`, or with its real outcome if the
item already finished.

There is no lease renewal frame: a `received` or `running` item is
not reassigned on a timer; it is resolved through reconcile at the next
`hello`.

#### Reference dispatch and `session_missing`

NCP 2.0 dispatches topic work by opaque host-owned pointer (`sessionRef`)
rather than mirroring native session tables into the Hub:

- **Reporting topic pointers:** When a host opens a new native session for a
  topic (on the first turn or after `newSession:true`), it reports the opaque
  `sessionRef` back to the Hub in `work.settle` (`result.sessionRef`) and/or
  `op.call` `native.created`. The Hub persists the pointer as an opaque string
  and MUST NOT fabricate or alter it.
- **Confirmed missing session (`session_missing`):** When a work offer supplies
  `sessionRef` and the host **confirms** that the referenced native session no
  longer exists, the host MUST fail the item permanently with code
  `session_missing` — either by settling `work.settle` with
  `outcome:"failed", reason:"session_missing"` (optional `result` MAY echo the
  missing `sessionRef` for diagnostics and MUST NOT return a replacement
  pointer), or by rejecting before execution in `work.receipt` with
  `outcome:"rejected", code:"session_missing"`.
- **No false absence claims:** Permission denials, authentication failures,
  busy locks, timeouts, and transient transport errors cannot establish session
  absence and MUST NOT return `session_missing`.
- **Retain pointer; never silently rebind:** On `session_missing`, both the
  host and the Hub MUST retain the topic's existing `sessionRef`. The host MUST
  NOT silently create a replacement session or rebind the topic, and the Hub
  MUST NOT automatically re-offer the failed item.
- **Owner resolution:** After `session_missing`, the Hub waits for an explicit
  human decision:
  - **Open a new session:** the Hub dispatches the next offer with
    `newSession:true` and omits `sessionRef`. The host discards the superseded
    mapping, creates a new native session, and reports its new opaque
    `sessionRef`. Replaying that offer under the same `claimKey` MUST NOT reset
    the newly created mapping again.
  - **Cancel:** the work remains failed/cancelled and the original pointer is
    preserved.
- **Non-resumable agents (`resumeByRef:false`):** When an agent declares
  `sessionRecovery:{resumeByRef:false}` with effective
  `onMissing:"new_session_with_notice"`, the gateway automatically starts a
  new session with `newSession:true` (omitting `sessionRef`) when the prior
  session cannot be resumed, and presents an explicit context-reset notice to
  the user. A non-resumable agent that declares `onMissing:"require_decision"`
  waits for the same explicit human decision as above before starting a new
  session.

### 5.4 Credit

- Credit is flow control, not permission. It is counted per
  `(agentId, channel)`.
- Initial credit comes from `hello`. The host returns credit with
  `credit.grant{agentId, channel, delta}` when it finishes or rejects an
  item, or when it wants more in flight.
- A new session resets credit to the values in its `hello`.
- `work.receipt` and `work.settle` never need credit. The Hub MUST always
  accept them.
- The Hub rotates among a host's agents so one busy agent cannot starve the
  others.

### 5.5 Host ledger

The host keeps a durable ledger keyed by `claimKey`. When an offer arrives:

| Ledger state for this `claimKey` | Action |
|---|---|
| absent | Store it, send `received`. |
| `received` / `running` | Send `received` again; do not start a second execution. |
| settled | Resend the stored `work.settle`. |

The host deletes a ledger entry after `work.settled` with status `ok`,
`duplicate` or `fenced`, or after the `settled` reconcile verdict. Ledger
size is bounded by in-flight credit plus `unknown` items.

## 6. Configuration

| `kind` | Replaces (NCP 1.x) | Scope |
|---|---|---|
| `capabilities` | `GET /capabilities` | agent |
| `bindings` | `GET /native/bindings` (authorization/pointer metadata only; not session mirror sync) | agent |
| `runtime_connections` | `GET /runtime/connections` | agent |
| `profile` | `GET /profile` | agent |
| `automations` | `GET /automations` | agent |
| `spaces` | `GET /spaces`, `GET /space-items/current` | agent |
| `stickers` | `GET /stickers` | agent |
| `declaration` | the approved connector declaration | agent |

- Each document has a monotonically increasing `version`.
- After `hello`, the Hub sends `config.set{agentId, kind, version, body}` for
  every kind whose version is newer than the one in `hello.config`.
- At runtime, whenever a document changes, the Hub sends `config.set` with
  the full body, or `config.changed{agentId, kind, version}` if the body is
  larger than 64 KiB. In that case the host fetches
  `GET /api/v2/machine/config/{agentId}/{kind}` with `If-None-Match`.
- The host answers `config.applied{agentId, kind, version}` after it has
  applied the document. A host MUST NOT poll configuration.
- When a grant is revoked, the revocation is sent before any other frame for
  that agent. The Hub re-checks high-risk grants when it issues a permit.

## 7. State (not durable)

`state.set{agentId, key, value, rev}` reports a value that the next report
fully replaces. The Hub keeps it in memory and fans it out to devices. It is
never written to durable storage except as an online/offline transition.

| `key` | Replaces (NCP 1.x) | Value |
|---|---|---|
| `ready` | presence windows, `POST /api/machine/presence` | `{ready, observedAt}` |
| `runtime` | `POST /runtime/report` | runtime version, capabilities, model, quota |
| `coding.host` | `POST /coding/connect`, `/codex/connect` | ephemeral host facts (not durable session mirrors) |
| `activity:<conversationId>` | running, waiting, tool and thinking indicators | `{state, detail?}` |
| `background:<conversationId>` | (new in NCP 2.0) | active background tasks orthogonal to `activity:<conversationId>` (in-memory only) |
| `binding:<bindingId>` | `POST /native/bindings/{id}/state` | ephemeral binding observation (not durable mirror state) |
| `interactions` | `POST /interactions/session` | interaction surface readiness |

Rules:

- Send `state.set` **only when the value changed**. An unchanged value MUST
  NOT be re-sent to refresh a timestamp. The session itself is the proof that
  the value is still current.
- `rev` increases per `(agentId, key)`. Receivers keep the highest `rev`.
- On a new session, the host sends the full current state once after
  `welcome`.
- The Hub drops all state of a host 30 s after its session dies.
  `state.clear{agentId, key}` removes one key explicitly. `agent.detach`
  clears all volatile state for the detached agent immediately.

### 7.1 Background task state and independent stop controls

Foreground turn progress (`activity:<conversationId>`) and topic background
tasks (`background:<conversationId>`) are modeled as orthogonal volatile
state keys:

- Clearing `activity:<conversationId>` when a foreground turn finishes MUST
  NOT clear `background:<conversationId>`.
- Clearing `background:<conversationId>` via `state.clear` when active
  background tasks drop to zero MUST NOT affect `activity:<conversationId>`.
- `background:<conversationId>` is strictly in-memory (zero durable writes),
  dropped after the 30 s disconnect grace period (or immediately on
  `agent.detach`), and replayed once after `welcome` on reconnect.

#### `background:<conversationId>` payload shape and bounds

The suffix `<conversationId>` MUST be a valid UUID. The encoded JSON value
MUST NOT exceed 16 KiB and `tasks` MUST contain between 1 and 20 entries
ordered by `startedAt` ascending. Violations are rejected with `bad_frame`.
When no active background tasks remain, the host MUST send
`state.clear{agentId, key:"background:<conversationId>"}` rather than
`count: 0`.

```json
{
  "count": 2,
  "overflowCount": 0,
  "lastActiveAt": "2026-12-25T02:18:40Z",
  "tasks": [
    {
      "id": "bg_01jfk9",
      "label": "Run unit tests",
      "source": "shell",
      "startedAt": "2026-12-25T02:10:02Z",
      "lastActiveAt": "2026-12-25T02:18:40Z",
      "cancellable": true,
      "statusText": "running test suite"
    }
  ]
}
```

| Field | Type | Required | Constraints |
|---|---|---|---|
| `count` | integer | yes | Active non-ambient background task count (`>= 1`). |
| `overflowCount` | integer | no | Number of active tasks omitted beyond the 20-item display cap (default `0`, `>= 0`). |
| `lastActiveAt` | RFC 3339 string | yes | Most recent activity timestamp across active background tasks. |
| `tasks` | array | yes | 1–20 entries ordered by `startedAt` ascending. |
| `tasks[].id` | string | yes | Stable session-scoped task identifier (1–128 bytes visible ASCII `0x21`–`0x7E`), referenced by stop control actions. |
| `tasks[].label` | string | yes | Short human-readable sanitized label (1–120 characters; MUST NOT contain credentials, secrets, or sensitive arguments). |
| `tasks[].source` | enum string | yes | One of `shell`, `subagent`, `mcp`, `workflow`, `other`. |
| `tasks[].startedAt` | RFC 3339 string | yes | Task start timestamp. |
| `tasks[].lastActiveAt` | RFC 3339 string | yes | Last observed output, progress, or liveness timestamp. |
| `tasks[].cancellable` | boolean | yes | Whether the host can safely stop this individual task; MUST be `false` when per-task stop is unavailable. |
| `tasks[].statusText` | string | no | Optional single-line status summary (at most 120 characters; no CR/LF; never raw logs). |

Throttling follows the change-only rule of section 7: report membership or
`cancellable` changes immediately; coalesce pure `lastActiveAt` /
`statusText` updates to at most once every 20 s; do not re-send unchanged
values solely to refresh timestamps.

#### Capability negotiation and `background_busy` queueing

Hosts advertise background-task support in their `runtime` / `coding.host`
capabilities:

- `backgroundTasks` (boolean): host emits `background:<conversationId>` state
  (only after the Hub negotiates support, so older Hubs do not receive
  unknown keys).
- `stopBackgroundTask` (boolean): host accepts the independent background
  stop actions below.
- `backgroundConcurrentInput` (boolean, default `false`): whether the host
  accepts a new foreground turn while background tasks are still running and
  the foreground is idle.
  - When `true`, new user messages, delegation results, and scheduled wakeups
    may start a new foreground turn immediately while background tasks
    continue.
  - When `false`, the Hub may queue incoming work directly while
    `background:<conversationId>` is active without issuing a doomed
    `work.offer`. If a race still delivers a `work.offer`, the host MUST
    decline it with
    `work.settle{outcome:"failed", code:"background_busy", requeue:true, safeToRetry:true}`
    so the Hub converges it into an explicit queued state and dispatches it
    on `state.clear("background:<conversationId>")` or after all background
    tasks finish, rather than polling in a silent retry loop.
- `perTaskStopAffordance` (boolean, default `false`): declares that the host
  can stop individual background tasks independently of foreground
  `interrupt`. When `true`, `coding.action` `kind:"interrupt"` cancels only
  the foreground turn and leaves background tasks running. When `false`
  (including older hosts), foreground `interrupt` remains fail-closed.

#### Independent background stop control actions

Two `coding.action` kinds on the `control` channel manage background tasks
independently of any foreground turn:

| `kind` | Payload | Scope | Queue `hold` |
|---|---|---|---|
| `stop_background_task` | `{taskId}` | Stops only the named `taskId`; does not cancel an active foreground turn or other background tasks. | No |
| `stop_all_background_tasks` | `{taskIds?}` | Stops all `cancellable:true` background tasks for the topic (optionally scoped to `taskIds`); does not cancel an active foreground turn. | No |

Rules:

- Neither action requires an active foreground `turnId`; both are valid while
  the topic's foreground state is `idle`.
- **Idempotent convergence (`task_finished`)**: if the target task has
  already completed or is no longer present, the host settles with
  `task_finished` (or `task_not_found`); the Hub converges the action as
  succeeded and clears any stale in-memory entry for that `taskId` rather
  than surfacing a failure or leaving a zombie entry.
- **Non-cancellable tasks**: attempting to stop a task with
  `cancellable:false` is refused with `task_not_cancellable`.
- **Disconnect uncertainty**: if the session drops after dispatch before a
  result arrives, the action stays `uncertain` and MUST NOT be automatically
  re-dispatched.

## 8. Messages, operations and reads

### 8.1 Streaming output

- **`draft.delta{messageId, conversationId, offset, text}`**: append-only
  text, not durable. The Hub forwards it to devices.
- **`message.commit{messageId, conversationId, revision, final, body, workId?, claimKey?}`**:
  the durable version. `body` may include optional `attachmentIds` and
  write-once `attachmentArtifacts` metadata (see
  [INTERACTIVE_APPS.md](INTERACTIVE_APPS.md)); identical replays are idempotent
  and conflicting artifact metadata returns `conflict`. A host MUST commit when
  at least one of the following happens, whichever comes first:
  - at least 1 s since the last commit;
  - at least 16 KiB of uncommitted text;
  - a segment or tool boundary;
  - the end of the turn (`final:true`).

  Optional top-level UUID correlation fields `workId` and `claimKey` link a
  commit (in particular a delayed `final:true` commit) back to the originating
  work dispatch so the Hub can distinguish a late completion of an earlier turn
  from an unconfirmed dispatch of the current turn:
  - `workId` (optional UUID): the `workId` of the originating dispatch.
  - `claimKey` (optional UUID): the `claimKey` of the originating dispatch.
    If `claimKey` is provided, `workId` MUST also be provided; sending
    `claimKey` without `workId`, or sending a malformed UUID in either field,
    is rejected with `bad_frame`.
  - Omitting both `workId` and `claimKey` is byte-for-byte compatible with
    earlier peers.
  - Replay identity for `(messageId, revision)` covers `workId` and `claimKey`
    when present: an identical replay is idempotent, and a conflicting
    correlation value on an existing revision returns `conflict`.

  The optional top-level string `clientMessageId` is the connector's own key
  for the message. The Hub keeps it so that a later question or approval that
  names the key finds this message. It is not part of the replay identity.

  **Rich fields.** A Hub that lists `"commit.rich.v1"` in `welcome.features`
  also accepts these optional members of an object `body`:

  | Field | Meaning |
  |---|---|
  | `kind` | `chat`, `activity` or `system` |
  | `label` | Short title, at most 80 UTF-16 code units |
  | `proactive` | The message was not asked for. Read on the first revision only. |
  | `process` | State of the run the message reports on |
  | `runtimeActivity` | State of one tool, task or request; needs `kind:"activity"` |

  - Without the feature a host MUST NOT send these fields. It uses the message
    publish and update interface for such messages.
  - An absent field keeps its stored value. `label:null` clears the label.
    `null` in `process` or `runtimeActivity` means absent.
  - A host SHOULD send the latest value of every rich field with each commit,
    so that a skipped revision loses nothing. It MUST commit when one of these
    fields changes.
  - The replay identity covers the rich fields.
  - Once a `process` has ended, a commit with a different `process` for the
    same message is acknowledged and ignored. Repeating the ended `process`
    unchanged does not block newer text.
  - A final commit of kind `activity` or `system` does not answer the turn. The
    host SHOULD omit `workId` and `claimKey` on such messages.
  - `process` and `runtimeActivity` require the `channel.metadata` capability.

  A commit with rich fields may be rejected permanently with one of the codes
  `conflict`, `artifact_conflict`, `attachment_unavailable` or
  `capability_denied`, besides those of section 3.4. The Hub reports the same
  refusals of a commit without rich fields as `bad_frame`, because earlier
  hosts do not know these codes.

`(messageId, revision)` is the idempotency key. The Hub MUST NOT show a
message as complete unless the final revision is committed. The host
allocates `messageId` (UUIDv7) before the first delta, so a retry cannot
create a second message.

### 8.2 Operations: `op.call` / `op.result`

Everything else is an operation with a request and one result:

```json
{"type":"op.call","agentId":"…","payload":{"callId":"<uuid>","op":"conversation.create","idempotencyKey":"<uuid>?","args":{}}}
{"type":"op.result","agentId":"…","payload":{"callId":"<uuid>","ok":true,"result":{}}}
{"type":"op.result","agentId":"…","payload":{"callId":"<uuid>","ok":false,"error":{"code":"…","message":"…","retryable":false}}}
```

- **Write ops** require `idempotencyKey`. The host generates it once per
  logical operation and reuses it on every retry. The Hub returns the first
  result for a repeated key for at least 24 hours. The key's lifetime MUST
  exceed the host's longest retry window.
- **Read ops** do not take `idempotencyKey` and are never persisted. If the
  session drops before the result arrives, the host simply calls again.
- `GET /api/v2/machine/ops/{idempotencyKey}` returns `done` (with the
  result), `in_progress`, `unknown` or `expired`. A lookup never creates
  work.

| `op` | Class | Replaces (NCP 1.x) |
|---|---|---|
| `conversation.create` | write | `POST /conversations` |
| `message.create` | write | `POST /conversations/{id}/messages` (non-streaming) |
| `message.update` | write | `PATCH /messages/{id}` |
| `file.attach` | write | `POST /conversations/{id}/files` (after upload, section 8.4) |
| `question.ask` / `question.get` | write / read | `POST`/`GET /conversations/{id}/questions` |
| `question.resolve` | write | `POST /questions/{id}/resolve` |
| `interaction.create` | write | `POST /conversations/{id}/interactions` |
| `approval.request` | write | `POST /coding/approvals`, `/codex/approvals` |
| `native.created` | write | `POST /native/created` (reports host-assigned opaque `sessionRef` topic pointer only) |
| `notification.create` / `notification.get` | write / read | `POST /notifications`, `GET /notifications/{id}` |
| `automation.create` / `automation.cancel` | write | `POST /automations`, `…/{id}/cancel` |
| `delegation.create` / `delegation.cancel` / `delegation.answer` | write | `POST /agent-call/delegations…`, `…/questions/{id}/answer` |
| `delegation.get` / `delegation.list` / `delegation.result` / `delegation.targets` | read | `GET /agent-call/…` |
| `conversation.list` / `conversation.messages` | read | `GET /conversations`, `GET /conversations/{id}/messages` |
| `interaction.list` | read | `GET /interactions` |
| `automation.list` | read | `GET /automations` |
| `space.list` | read | `GET /spaces` |
| `space.context.search` / `space.context.get` | read | `GET /spaces/{id}/context…` |
| `space.issue.list` / `space.issue.get` | read | `GET /spaces/{id}/issues…` |
| `space.item.current` | read | `GET /space-items/current` |
| `profile.get` | read | `GET /profile` |
| `sticker.list` | read | `GET /stickers` |
| `capability.list` | read | `GET /capabilities` |
| `space.context.write` | write | `POST`/`PATCH /spaces/{id}/context…` |
| `space.item.action` | write | `POST /space-items/actions` |
| `profile.update` | write | `PATCH /profile` |
| `sticker.create` | write | `POST /stickers` |
| `capability.host_key` | write | `POST /capability-resources/{id}/host-key` |
| `media.image.create` / `media.speech.create` | write | `POST /image-generation/jobs`, `/speech-generation/jobs` |
| `media.image.get` / `media.speech.get` / `media.catalog` | read | `GET …-generation…` |

Unknown `op`: `ok:false, code:"unknown_op"`. A Hub that has not implemented
an op MUST return `code:"unavailable"`, never a fake success.

#### Scoped interactive state

Negotiate `interactive.state.v1` for both operations and `op.read.v1` for
reads. The [interactive contract](INTERACTIVE_APPS.md#connector-interface)
defines authorization, limits, results, errors and replay. Use the same
NCP 1.x routes on peers supporting only that interface. Never change
transport after an uncertain publish until its result is recovered.

| Operation | Class | Exact `args` |
| --- | --- | --- |
| `interactive.state.get` | unrecorded read | `conversationId`, `artifactAttachmentId` |
| `interactive.state.publish` | write | `conversationId`, `artifactAttachmentId`, `expectedVersion`, `expectedRevision`, `operationId`, `content` |

Supply the source `conversationId` from the active turn. Publish requires a
stable frame `idempotencyKey` in addition to the logical `operationId`.
Return the HTTP result unchanged. Never include private view state.

#### Write operation payload fields

Unless noted otherwise, `args` carries the path identifier(s) plus the
corresponding NCP 1.x JSON request body, and `result` renames the primary
resource `id` to a typed identifier and omits `null` fields. Large request
fields marked as *diff-only* are returned only when the stored value differs
from `args` (including an explicit `null` when the stored value is empty);
hosts reconstruct the full NCP 1.x view from `args` when omitted.

Errors return `error{code, message, retryable}` preserving NCP 1.x error
codes. When the Hub cannot confirm whether a write committed, it returns
`error{code:"operation_unconfirmed", retryable:true}` and the host MUST retry
with the same `idempotencyKey`.

| `op` | `args` | `result` |
|---|---|---|
| `conversation.create` | `title`, `clientConversationId?`, `projectId?` | `conversationId`, `agentId`, `title`, `projectId?`, `spaceId?`, `botId?`, `createdAt`, `updatedAt` |
| `message.create` | `conversationId` + non-streaming NCP 1.x message body (rejects `streaming:true`, requires `ops.ext.v1` for `stickerImage`) | `messageId`, `conversationId`, `revision`, `kind`, `label?`, `streaming`, `status`, `createdAt`, `updatedAt`, `attachments[{id,name,mimeType,size}]?`, `sticker?`, `detailsExpired?`; diff-only: `text`, `process`, `runtimeActivity` |
| `message.update` | `messageId` + NCP 1.x message patch body | Same as `message.create` without `process` / `runtimeActivity` (diff-only: `text`); incremental delta updates return `messageId`, `revision`, `accepted`, `detailsExpired?` |
| `question.ask` | `conversationId`, `clientRequestId`, `title`, `questions`, `matterId?` | `questionId`, `conversationId`, `title`, `status`, `createdAt`, `answerMessageId?`, `answers?`, `matterId?`, `humanRequest?`; diff-only: `questions` |
| `question.resolve` | `questionId` (no extra fields allowed) | `questionId`, `conversationId`, `title`, `questions`, `status`, `createdAt`, `answerMessageId?`, `answers?`, `matterId?`, `humanRequest?` |
| `interaction.create` | `conversationId`, `version`, `clientRequestId`, `epoch`, `kind`, `title`, `details`, `scope`, `note?`, `fields`, `actions`, `expiresAt` | `interactionId`, `conversationId`, `messageId`, `version`, `clientRequestId`, `epoch`, `kind`, `title`, `status`, `createdAt`, `expiresAt`, `response?`, `resolution?`; diff-only: `details`, `scope`, `note`, `fields`, `actions` |
| `approval.request` | `instanceId`, `requestKey`, `approval` (see `typescript/contracts/coding.ts`) | `approvalId`, `status` |
| `notification.create` | `title`, `body?`, `priority?`, `conversationId?`, `sourceConversationId?`, `clientMessageId?`, `summary?`, `category?`, `link?`, `dedupe_key?`, `state?`, `renotify_after?`, `metrics?`, `retry?`, `expire?` | `notificationId`, `clientMessageId?`, `source`, `sourceName`, `agentId?`, `conversationId?`, `title`, `summary?`, `category`, `link?`, `priority`, `createdAt`, `readAt?`, `handledAt?`, `pending?`, `confirmable?`, `renotifyAfter?`, `metrics?`, `state?`, `repeatCount?`, `lastSeen?`, `history?`; diff-only: `body` |
| `automation.create` | `operationId`, `conversationId`, `instruction`, and one of `afterMinutes`, `at`, or `github` | `automationId`, `conversationId`, `purpose`, `createdBy`, `trigger`, `timezone`, `label`, `notifyOnFinish`, `state`, `stateReason?`, `nextDueAt?`, `waitingReason?`, `fires`, `lastFiredAt?`, `createdAt`, `updatedAt`; diff-only: `instruction` |
| `automation.cancel` | `automationId` (no extra fields allowed) | Same as `automation.create` with full `instruction` |
| `delegation.create` | `clientRequestId`, `callerConversationId`, `target?`, `targetConversationId?`, `brief`, `matterId?`, `attachmentIds?` | `delegationId`, `matterId?`, `rootId`, `parentId?`, `depth`, `callerAgentId`, `callerConversationId`, `callerBot?`, `targetAgentId`, `targetConversationId`, `inputMessageId`, `state`, `failureReason?`, `stalled`, `waitingWakeup?`, `nextWakeup?`, `quotaResumeAt?`, `resultMessageId?`, `queueDeadline?`, `createdAt`, `updatedAt`, `completedAt?`; diff-only: `brief` |
| `delegation.cancel` | `delegationId` (no extra fields allowed) | Same as `delegation.create` with full `brief` |
| `delegation.answer` | `questionId`, `callerConversationId`, `decision`, `answers?` | `questionId`, `status` (`"submitted"`) |
| `profile.update` | At least one of `name`, `avatarAttachmentId`, `avatarEmoji`, `avatarPreset` (at most one avatar field) | `agentId`, `name`, `kind`, `connector?`, `capabilities`, `host?`, `runMode`, `online`, `lastSeenAt?`, `createdAt`, `avatar?`, `replySpeech`, `avatarAttachmentId?`, `avatarEmoji?`, `avatarPreset?`, `runtimeCapabilities`, `avatarPresetImage?` |
| `native.created` | `instanceId`, `sourceKey`, `sessionRef`, `conversationId`, `messageId` | `bindingId`, `sessionId`, `conversationId`, `provider`, `state`, `revision`, `importHistory`, `importedCount`, `error?`, `online`, `capabilities`, `instanceId`, `sourceKey`, `sessionRef`, `descriptor` |
| `capability.host_key` | `resourceId`, `observedHostKeySha256`, `expectedUpdatedAt` | `resourceId`, `hostKeyState` |
| `file.attach` | `conversationId`, `clientFileId`, `name`, `size`, `referenceRequestId?` | `attachmentId`, `name`, `mimeType`, `size`, `url`, `source`, `agentOnline` |
| `sticker.create` | `clientStickerId`, `attachmentId`, `name`, optional `emoji`, `tags`, `packName` | `stickerId`, `packId`, `name`, `emoji`, `tags`, `creatorAgentId?`, `attachmentId`, `width`, `height` |
| `media.image.create` | `clientRequestId`, `prompt` | `jobId`, `clientRequestId`, `status`, `createdAt`, `updatedAt`, `attachmentId?`, `error?`, `errorCode?` |
| `media.speech.create` | `clientRequestId`, `text`, optional `voice`, `format`, `speed`, `emotion`, `style` | Image job fields plus `durationMs?`, `format?` |

Hosts MUST negotiate `ops.ext.v1` before sending these three operations or
`message.create` with `stickerImage: {attachmentId, name}`. Use attachment
references only. On older sessions use the existing HTTPS routes for new
requests. After an uncertain result, recover the original operation before
choosing a different transport. A media job result confirms admission only.
A replay returns the original admission and MUST NOT start another generation.

#### Read operations

A Hub that lists `"op.read.v1"` in `welcome.features` answers the read
operations in the table below. Without it, a host MUST use the NCP 1.x routes.

`args` holds strings only. `result` is the JSON body of the NCP 1.x route,
unchanged, and the same permission checks apply. Arguments marked † are
required UUIDs. A missing required argument, or one that is not listed,
returns `validation_error`.

| `op` | `args` |
|---|---|
| `capability.list` | – |
| `profile.get` | – |
| `interaction.list` | `epoch` |
| `conversation.list` | `query`, `agentId`, `spaceId`, `includeArchived`, `limit`, `offset`, `conversationId` |
| `conversation.messages` | `conversationId`†, `limit`, `before`, `after`, `around`, `includeActivity`, `callerConversationId` |
| `automation.list` | `conversationId` |
| `sticker.list` | `query`, `offset`, `limit`, `packId` |
| `delegation.targets` | `conversationId` |
| `delegation.list` | – |
| `delegation.get` / `delegation.result` | `delegationId`† |
| `space.list` | `conversationId` |
| `space.context.search` | `spaceId`†, `q`, `conversationId` |
| `space.context.get` | `spaceId`†, `entryId`†, `conversationId` |
| `space.item.current` | `conversationId` |
| `space.issue.list` | `spaceId`†, `conversationId`, `lifecycle`, `workStatus`, `assigneeAgentId`, `needsHuman`, `repo`, `limit` |
| `space.issue.get` | `spaceId`†, `itemId`†, `conversationId` |

In `conversation.messages`, `conversationId` is the conversation to read and
`callerConversationId` is the one the caller works in (the NCP 1.x query
parameter `conversationId`).

- **Refusals.** When the route itself refuses the request, `error` also carries
  `status`, the HTTP status NCP 1.x would have returned, for example
  `{"code":"not_found","message":"…","retryable":false,"status":404}`. A host
  may treat 400, 403, 404, 410 and 422 as the final answer. An error without
  `status` says nothing about the resource.
- **Limits.** The Hub bounds the time and size of a read. A result that does
  not fit returns `too_large`; the host then uses the NCP 1.x route.
- **Fallback.** Reads have no side effects. When a read times out, the session
  ends, or the op is `unknown_op` or `unavailable`, the host may ask the
  NCP 1.x route at once.
- **Excluded.** Long polls and responses that contain credentials have no read
  operation, because results may be kept in memory for replay.

#### State-report operations

A Hub that lists `"op.report.v1"` in `welcome.features` accepts the unrecorded
state-report operations below over `op.call`. Without this feature, a host MUST
use the NCP 1.x routes.

| `op` | Replaces (NCP 1.x) | `args` |
|---|---|---|
| `runtime.report` | `POST /runtime/report` | JSON body of the NCP 1.x route |
| `coding.connect` | `POST /coding/connect` | JSON body of the NCP 1.x route |
| `coding.session` | `POST /coding/session` | JSON body of the NCP 1.x route |

- **No idempotency key or op record.** Later reports overwrite earlier state, so
  `idempotencyKey` MUST be omitted (providing one is rejected with `bad_frame`)
  and the Hub MUST NOT persist `machine_operations` records. An empty NCP 1.x
  `204 No Content` response yields `result: null`.
- **Refusals.** Business refusals carry HTTP `status` in `error` (for example
  `403`, `409`, `410`), matching the NCP 1.x route. A host MUST return that
  refusal to the connector without falling back, regardless of the error code.
- **Fallback.** A host MAY use the NCP 1.x route only if it never sent the
  report on the session or the Hub explicitly replied with `unknown_op` or
  `unavailable` without an HTTP `status`.
- **Unconfirmed reports.** After dispatch, a timeout, a disconnect while
  awaiting the reply, or any other error without `status` MUST be reported
  as a failure to the connector. The host MUST NOT replay the report on
  NCP 1.x. The connector can submit its current state in a new report.

#### Retired mirror-sync write operations

Under the NCP 2.0 minimal pointer contract, the Hub does not mirror full host
session state, native session catalogs, or full native transcript ingestion.
The following NCP 1.x write operations are **deprecated and removed** from the
NCP 2.0 standard `op.call` vocabulary:

- `coding.session.upsert` (NCP 1.x `POST /coding/session`, `/codex/session`)
- `catalog.upsert` (NCP 1.x `POST /native/catalog`)
- `native.ingest` (NCP 1.x `POST /native/bindings/{id}/ingest`)

An NCP 2.0 host MUST NOT send these operations. If a legacy client sends any
retired mirror-sync operation over `op.call`, the Hub MUST reject it with
`op.result{ok:false, error:{code:"unavailable", retryable:false, message:"…"}}`
stating that mirror-sync writes are retired from NCP 2.0 — it MUST NOT persist
mirror records or return a fake success. Callers that need live native session
verification, native history, or tool details MUST use on-demand Hub → host
reads (section 8.3).

### 8.3 Hub → host reads

`rpc.call{callId, method, args, timeoutMs}` / `rpc.result{callId, ok, result|error}`
lets the Hub ask a host on demand for live data that the host owns — such as
remote file listings (`directories.browse`), non-pushed control wakeups
(`runtime.poll`), native session lookups/verification, native history
inspection, and tool-call or process details — instead of mirroring those
datasets into the Hub.

Rules and bounds:

- **Method declaration.** The host declares supported methods in
  `hello.rpcMethods` (section 4.1). The Hub MUST only invoke declared methods;
  calls for undeclared methods fail locally without emitting `rpc.call`.
- **Relative deadline.** `timeoutMs` is the remaining budget in milliseconds
  (default `10000`, i.e. 10 seconds), avoiding clock-skew assumptions between
  peers. Results arriving after timeout or cancellation are silently discarded.
- **Concurrency and size limits.** At most **16** concurrent in-flight
  `rpc.call` requests per host session; each `rpc.result.result` payload MUST
  NOT exceed **256 KiB** (262,144 bytes). Count the UTF-8 bytes of the
  `result` JSON value as sent, including its own quotes or delimiters,
  escapes and internal whitespace. Exclude the field name, surrounding
  whitespace and envelope. Larger results fail the call with `too_large`.
  The complete frame remains subject to section 3.1.
- **Disconnect and detach semantics.** Calls are memory-only on both sides and
  are never retried. If the session disconnects, expires, or is replaced by a
  new `hello` — or if an agent-scoped call's agent detaches or loses admission
  — all affected in-flight calls MUST fail immediately with `unavailable`.
  Anything whose result must survive a restart is a work item, not an RPC.

### 8.4 Files and private requests

#### Credential resolution

With `capability.resolve.v2`, a trusted host uses
`POST /api/v2/machine/capability-resources/{id}/resolve` over HTTPS with the
machine bearer credential, `X-Nilo-Agent-Id: <uuid>`, and a JSON body of
`{}` or `{"browserForm":true}` for browser form use. Use a 25 second timeout
and refuse redirects. Without this feature, use the existing authenticated
HTTPS resolution route. The Hub MUST verify the current agent binding,
resource grant and revision before disclosing a value, including after a
remote lookup. Every response MUST carry `Cache-Control: no-store`.

Credential resolution is never a stream operation. Hubs MUST reject a
legacy `capability.resolve` frame with `unavailable` and `retryable:false`.
Hosts and Hubs MUST keep returned values out of frames, operation records,
replay buffers, logs and persistent caches.

#### File transfers

Bytes never travel inside frames:

- **Upload:** `POST /api/v2/machine/uploads` (streamed body, machine bearer
  auth, advertised via `welcome.features` entry `"uploads.v2"`):
  - Required request headers: `Authorization: Bearer <machine credential>`,
    `X-Nilo-Agent-Id: <uuid>`, `Content-Type: <mime>`.
  - Filename: `X-Nilo-Filename` (raw filename or RFC 5987 `UTF-8''<encoded>`)
    for streamed byte bodies (`application/octet-stream` or specific media
    type); `multipart/form-data` with a single `file` part is also accepted
    for transition compatibility.
  - Optional idempotency header: `Idempotency-Key: <uuid>`. Within the
    retention window, repeating the same key and identical byte SHA-256 for
    the same agent returns the original upload record without storing a
    duplicate; reusing a key with different bytes fails with `409`
    (`idempotency_conflict`).
  - Response (`201 Created`, `Cache-Control: no-store`):
    `{"uploadId":"<uuid>","attachmentId":"<uuid>","name":"…","mimeType":"…","size":123,"sha256":"<64-hex>","url":"…"}`.
    A later write op or message commit references the returned `attachmentId`.
  - Error statuses: `400` (`validation_error`), `401` (`machine_unauthenticated`),
    `403` (`agent_unavailable`), `409` (`idempotency_conflict` / `expired`),
    `413` (`file_too_large`).
- **Download** for a `file.transfer` work item: the offer carries a
  short-lived download path; the host fetches it with bearer auth.
- Upload and download size limits come from the `capabilities` document.

## 9. Telemetry and errors

- `telemetry{batch}`: aggregated counters and histograms, at most one frame
  per minute per host. Not durable per frame; the Hub aggregates.
- `error{code, message, refSeq?, refType?, refId?}` reports a frame-level
  error. `refSeq` is the upstream `seq` of the frame it is about.
  Codes: `unknown_type`, `bad_frame`, `stale_session`, `agent_unavailable`,
  `rate_limited` (with `retryAfterMs`), `too_large`, `unavailable`. Section
  3.4 says which are permanent and which are deferrals. Section 8.1 adds
  codes for a rich `message.commit`.
- A Hub that is overloaded answers upstream POSTs with 429 and
  `Retry-After`. `work.receipt` and `work.settle` are exempt from per-tenant
  write throttling.

## 10. Local Transport (connector ↔ Core)

- **Socket:** Core listens on a Unix domain socket on Unix-like systems, and
  a named pipe on Windows, with per-user permissions. The path is given to
  the connector in its launch environment as `NILO_CORE_SOCKET`, along with a
  per-process session secret in `NILO_CORE_SECRET`. The secret MUST NOT be
  logged or passed as an argument.
- **Framing:** newline-delimited JSON. Each line is one NCP 2 envelope.
- **Handshake:** the connector sends `hello` with one agent and
  `"hostKind":"connector"`, plus `{"secret":"…"}`. Core answers `welcome`. Core
  checks the secret, the process identity where the OS allows it, and the
  approved declaration. The connector never holds Hub credentials.
- **Frame flow:** all frames in sections 5–9 flow unchanged, scoped to the
  connector's agent. Core multiplexes them onto its single Hub Stream and
  adds its own guarantees:
  - Core keeps the host ledger (section 5.5) and the upstream outbox. A
    connector MAY therefore keep only in-memory state, provided it reports
    `work.start`, waits for Core to acknowledge it (below), and only then
    calls its upstream, and settles after.
  - Core caches configuration, and pushes `config.set` to the connector
    without contacting the Hub.
  - Core de-duplicates `state.set` against its last value and coalesces
    `draft.delta` per 50 ms before sending upstream.
- **Acknowledgement:** a connector acknowledges a pushed offer with
  `work.receipt`; Core treats that as the connector's durable acceptance.
- **Durable acknowledgement from Core:** on Local Transport the envelope
  `ack` that Core sends means "durably recorded", not just "read". Core MUST
  write a connector frame's effect to its ledger or outbox before its `seq` is
  covered by an `ack`. Core sends the `ack` within 100 ms. When it has no
  other frame for the connector it sends `{"v":2,"type":"ack","seq":…,"ack":…}`,
  a frame that carries only the envelope. A connector with an external side
  effect MUST NOT call its upstream until the `seq` of its `work.start` is
  acknowledged. If the connection drops before that, it does not start: the
  item is still `received` in Core's ledger, and reconcile decides it
  (`permit` or `cancel`). A crash between the acknowledgement and the settle
  is the `unknown` case of section 5.3.
- **Standalone hosts:** a connector without Core speaks Hub Stream
  (section 3) with `hostKind:"standalone"`, exactly one agent, and its own
  pairing credential. It MUST implement the ledger itself.

## 11. Conformance

The conformance suite (`conformance.py --ncp2`) MUST cover at least:

1. **Handshake:** `hello`/`welcome`, epoch takeover, and `stale_session`
   rejection.
2. **Idle:** a host with no work, idle for 5 minutes, produces zero
   persisted records and sends only keepalives.
3. **Delivery:** offer, receipt, start, settle, with duplicate offers and
   duplicate settles.
4. **Lost frames:** lost `work.settled` followed by a resend (`duplicate`);
   lost receipt followed by a re-offer with the same `claimKey`.
5. **Unknown:** a crash after `work.start` → reconcile → `unknown` → no
   automatic re-offer.
6. **Credit:** credit exhaustion and the Hub's round-robin across agents.
7. **Configuration:** `config.set` on change only, and version catch-up at
   `hello`.
8. **State:** `state.set` de-duplication; no re-send of unchanged values.
9. **Streaming:** `draft.delta` plus the `message.commit` cadence, and an
   idempotent commit retry.
10. **Operations:** write-op idempotency, read ops that are not persisted,
    and `unavailable` (with `retryable:false`) for unimplemented or retired
    mirror-sync ops (`coding.session.upsert`, `catalog.upsert`,
    `native.ingest`).
11. **Local Transport:** secret check, multiplexing, ledger ownership, and
    no upstream call before `work.start` is acknowledged; a connection drop
    between `work.start` and its `ack` leaves the item startable after
    reconcile, never `unknown`.
12. **Outbox:** a permanently rejected frame between two valid ones does not
    stop the second; a deferred frame is resent after `retryAfterMs`; a late
    POST from a taken-over session, including an empty keepalive, gets
    `stale_session` and applies nothing; after a new `hello` the host sends
    no frame of the old session, and pending commits and write operations
    arrive once under the new session.

Peers implementing the minimal pointer contract additionally verify
`sessionRecovery` declaration validation (rejecting `resumeByRef:true` with
`onMissing:"new_session_with_notice"`), `session_missing` pointer retention
without silent rebinding, explicit `newSession:true` replacement, and
`unavailable` rejection of retired mirror-sync operations.

Peers implementing negotiated control work and Hub → host RPC additionally
verify that:
- non-delivery work kinds not declared in `hello`/`agent.attach` `workKinds`
  are never offered even when channel credit is positive, and declared kinds
  are echoed and dispatched;
- `rpc.call` enforces declared `rpcMethods`, concurrency/timeout/size bounds,
  discards late results, and fails waiting calls immediately with `unavailable`
  when the session disconnects or is replaced;
- `op.report.v1` operations execute without `idempotencyKey` and without
  persisting operation idempotency records.
