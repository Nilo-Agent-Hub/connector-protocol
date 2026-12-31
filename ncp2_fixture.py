# SPDX-License-Identifier: MIT
"""Self-contained offline NCP 2.0 reference fixture for Section 11 conformance.

Implements an in-process loopback Hub (HTTP + SSE), a Core/Host with durable
ledger and session-scoped upstream outbox, and a Local Transport (Unix domain
socket NDJSON) connector to exercise all twelve scenarios in NCP2.md section 11
offline without external services.

Results from this module are strictly offline fixture checks and MUST NOT be
presented as interoperability results against an external implementation.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
import datetime
import hashlib
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socket
import tempfile
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit
import uuid


SCENARIOS: Tuple[Tuple[int, str, str], ...] = (
    (1, "handshake", "Handshake"),
    (2, "idle", "Idle"),
    (3, "delivery", "Delivery"),
    (4, "lost_frames", "Lost frames"),
    (5, "unknown", "Unknown"),
    (6, "credit", "Credit"),
    (7, "configuration", "Configuration"),
    (8, "state", "State"),
    (9, "streaming", "Streaming"),
    (10, "operations", "Operations"),
    (11, "local_transport", "Local Transport"),
    (12, "outbox", "Outbox"),
)

SCENARIO_BY_SLUG = {slug: (num, slug, title) for num, slug, title in SCENARIOS}
SCENARIO_BY_NUM = {num: (num, slug, title) for num, slug, title in SCENARIOS}

PERMANENT_ERROR_CODES = frozenset({"unknown_type", "bad_frame", "too_large", "agent_unavailable"})
DEFERRED_ERROR_CODES = frozenset({"rate_limited", "unavailable"})

WRITE_OPS = frozenset({
    "conversation.create",
    "message.create",
    "message.update",
    "file.attach",
    "question.ask",
    "question.resolve",
    "interaction.create",
    "approval.request",
    "native.created",
    "notification.create",
    "automation.create",
    "automation.cancel",
    "delegation.create",
    "delegation.cancel",
    "delegation.answer",
    "space.context.write",
    "space.item.action",
    "profile.update",
    "sticker.create",
    "capability.host_key",
    "media.image.create",
    "media.speech.create",
})

RETIRED_MIRROR_OPS = frozenset({
    "coding.session.upsert",
    "catalog.upsert",
    "native.ingest",
})

READ_OPS = frozenset({
    "capability.list",
    "profile.get",
    "interaction.list",
    "conversation.list",
    "conversation.messages",
    "automation.list",
    "sticker.list",
    "question.get",
    "notification.get",
    "delegation.get",
    "delegation.list",
    "delegation.result",
    "delegation.targets",
    "space.list",
    "space.context.search",
    "space.context.get",
    "space.item.current",
    "space.issue.list",
    "space.issue.get",
    "media.image.get",
    "media.speech.get",
    "media.catalog",
})

REPORT_OPS = frozenset({
    "runtime.report",
    "coding.connect",
    "coding.session",
})

DEFAULT_WORK_KINDS = frozenset({
    "chat.message",
    "coding.turn",
})

SUPPORTED_CONTROL_WORK_KINDS = frozenset({
    "coding.action",
    "approval.resolve",
    "runtime.request",
})

REFERENCE_FEATURES: Tuple[str, ...] = (
    "uploads.v2",
    "presence.session",
    "runtime.poll",
    "commit.rich.v1",
    "runtime.report.quiet",
    "op.read.v1",
    "op.report.v1",
)

RPC_DEFAULT_TIMEOUT_MS = 10_000
RPC_MAX_CONCURRENT = 16
RPC_MAX_RESULT_BYTES = 256 * 1024

LARGE_CONFIG_THRESHOLD_BYTES = 64 * 1024
COMMIT_BYTES_THRESHOLD = 16 * 1024
MAX_FRAME_BYTES = 1024 * 1024


@dataclass
class ScenarioResult:
    id: int
    slug: str
    title: str
    status: str  # "PASS", "SKIP", "FAIL"
    mode: str    # "fixture" or "live"
    detail: str
    checks: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "slug": self.slug,
            "title": self.title,
            "status": self.status,
            "mode": self.mode,
            "detail": self.detail,
            "checks": list(self.checks),
        }


def parse_scenario_selection(raw: Optional[Sequence[str]]) -> Optional[List[str]]:
    """Resolve CLI scenario numbers or slugs to ordered canonical slugs."""
    if not raw:
        return None
    chosen: List[str] = []
    seen = set()
    for item in raw:
        for token in item.split(","):
            tok = token.strip().lower().replace("-", "_")
            if not tok:
                continue
            if tok.isdigit():
                num = int(tok)
                if num not in SCENARIO_BY_NUM:
                    raise ValueError(f"Unknown scenario number: {token}")
                slug = SCENARIO_BY_NUM[num][1]
            elif tok in SCENARIO_BY_SLUG:
                slug = tok
            else:
                raise ValueError(f"Unknown scenario name: {token}")
            if slug not in seen:
                seen.add(slug)
                chosen.append(slug)
    if not chosen:
        raise ValueError("Empty scenario selection")
    return chosen


def make_uuid7() -> str:
    """Generate an RFC 9562 UUIDv7 string using only the standard library."""
    ms = time.time_ns() // 1_000_000
    rand = os.urandom(10)
    raw = bytearray(16)
    raw[0:6] = ms.to_bytes(6, "big")
    raw[6] = (0x70 | (rand[0] & 0x0F))
    raw[7] = rand[1]
    raw[8] = (0x80 | (rand[2] & 0x3F))
    raw[9:16] = rand[3:10]
    return str(uuid.UUID(bytes=bytes(raw)))


def make_frame(
    kind: str,
    seq: int,
    ack: int,
    payload: Dict[str, Any],
    agent_id: Optional[str] = None,
) -> Dict[str, Any]:
    f: Dict[str, Any] = {
        "v": 2,
        "type": kind,
        "seq": seq,
        "ack": ack,
        "ts": time.time_ns() // 1_000_000,
        "payload": payload,
    }
    if agent_id is not None:
        f["agentId"] = agent_id
    return f


def compute_work_digest(kind: str, data: Any) -> str:
    canonical = json.dumps({"kind": kind, "data": data}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _wire_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _raw_values(text: str) -> Iterable[Tuple[Optional[str], str]]:
    """Yield immediate object members or array elements of already validated JSON.

    raw_decode locates the end of each value, including nested containers and
    escaped strings. Keep the original spelling, including interior whitespace.
    """
    decoder = json.JSONDecoder()
    pos = 1
    while True:
        while text[pos] in " \t\r\n,":
            pos += 1
        if text[pos] in "]}":
            return
        key = None
        if text[0] == "{":
            key, pos = decoder.raw_decode(text, pos)
            while text[pos] in " \t\r\n:":
                pos += 1
        _, end = decoder.raw_decode(text, pos)
        yield key, text[pos:end]
        pos = end


def _upstream_sizes(text: str, frames: List[Dict[str, Any]]) -> List[Tuple[int, int]]:
    """Count UTF-8 bytes of each frame and its RPC result on the wire."""
    array = dict(_raw_values(text.strip()))["frames"]
    sizes = []
    for frame, (_, raw) in zip(frames, _raw_values(array)):
        size = len(raw.encode("utf-8"))
        result_size = 0
        if frame.get("type") == "rpc.result" and isinstance(frame.get("payload"), dict):
            payload = dict(_raw_values(raw))["payload"]
            result = dict(_raw_values(payload)).get("result", "")
            result_size = len(result.encode("utf-8"))
        sizes.append((size, result_size))
    return sizes


_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_BACKGROUND_TASK_SOURCES = frozenset({"shell", "subagent", "mcp", "workflow", "other"})
_BACKGROUND_STATE_MAX_BYTES = 16 * 1024
_BACKGROUND_STATE_MAX_TASKS = 20


def _is_valid_uuid(value: Any) -> bool:
    return isinstance(value, str) and bool(_UUID_RE.match(value))


def _is_valid_rfc3339(value: Any) -> bool:
    if not isinstance(value, str) or not value or "T" not in value:
        return False
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        dt = datetime.datetime.fromisoformat(candidate)
    except ValueError:
        return False
    return dt.tzinfo is not None


def _is_visible_ascii(value: str) -> bool:
    return all(0x21 <= ord(ch) <= 0x7E for ch in value)


def _validate_background_state_value(key: str, value: Any) -> bool:
    conv_id = key[len("background:"):]
    if not _is_valid_uuid(conv_id) or not isinstance(value, dict):
        return False
    if len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) > _BACKGROUND_STATE_MAX_BYTES:
        return False
    count = value.get("count")
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        return False
    overflow = value.get("overflowCount", 0)
    if isinstance(overflow, bool) or not isinstance(overflow, int) or overflow < 0:
        return False
    if not _is_valid_rfc3339(value.get("lastActiveAt")):
        return False
    tasks = value.get("tasks")
    if not isinstance(tasks, list) or not (1 <= len(tasks) <= _BACKGROUND_STATE_MAX_TASKS):
        return False
    for item in tasks:
        if not isinstance(item, dict):
            return False
        tid = item.get("id")
        if not isinstance(tid, str) or not (1 <= len(tid.encode("utf-8")) <= 128) or not _is_visible_ascii(tid):
            return False
        label = item.get("label")
        if not isinstance(label, str) or not (1 <= len(label) <= 120) or not label.strip():
            return False
        if item.get("source") not in _BACKGROUND_TASK_SOURCES:
            return False
        if not _is_valid_rfc3339(item.get("startedAt")) or not _is_valid_rfc3339(item.get("lastActiveAt")):
            return False
        if not isinstance(item.get("cancellable"), bool):
            return False
        if "statusText" in item and item["statusText"] is not None:
            st = item["statusText"]
            if not isinstance(st, str) or len(st) > 120 or "\n" in st or "\r" in st:
                return False
    return True


def _canonical_settlement_content(payload: Dict[str, Any]) -> Tuple[Any, ...]:
    """Compare settlement content (outcome, reason, result) ignoring key order and resultDigest."""
    outcome = payload.get("outcome")
    reason = ("present", payload["reason"]) if "reason" in payload else ("absent",)
    result = ("present", _canonical_json(payload["result"])) if "result" in payload else ("absent",)
    return (outcome, reason, result)


def _format_iso_utc(ts: float) -> str:
    dt = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def sample_declaration(connector_id: str = "org.example.ncp2.fixture", version: str = "1.0.0") -> Dict[str, Any]:
    return {
        "schemaVersion": 1,
        "id": connector_id,
        "name": "Example NCP2 Fixture",
        "version": version,
        "protocol": {"major": 1, "minor": 3},
        "capabilities": ["channel.receive", "channel.send"],
    }


class _ReferenceHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class ReferenceHub:
    """In-memory reference NCP 2.0 Hub over loopback HTTP + SSE.

    Strictly tracks durable writes (`durable_writes`) separately from volatile
    in-memory state (keepalives, `state.set`, `draft.delta`, read ops, `telemetry`).
    """

    def __init__(
        self,
        *,
        sse_comment_interval: float = 0.05,
        default_offer_ttl: float = 15.0,
        unimplemented_ops: Optional[Iterable[str]] = None,
        limited_output_profile: bool = False,
    ) -> None:
        self.sse_comment_interval = sse_comment_interval
        self.default_offer_ttl = default_offer_ttl
        self.unimplemented_ops = set(unimplemented_ops or {"sticker.create", "media.speech.create"})
        self.limited_output_profile = limited_output_profile

        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.closed = threading.Event()

        # Durable storage accounting
        self.durable_writes: int = 0
        self.durable_log: List[str] = []

        # Credential-indexed hosts (NCP2.md §4.1: credential defines host identity)
        self.hosts: Dict[str, Dict[str, Any]] = {}
        # sessionId -> session record
        self.sessions: Dict[str, Dict[str, Any]] = {}
        # agentId -> enrollment record (approved declaration, host credential, config docs, work)
        self.agents: Dict[str, Dict[str, Any]] = {}
        # workId -> work item record
        self.works: Dict[str, Dict[str, Any]] = {}
        # claimKey -> workId
        self.claims: Dict[str, str] = {}

        # Non-durable state: (agentId, key) -> {value, rev}
        self.states: Dict[Tuple[str, str], Dict[str, Any]] = {}
        # Non-durable drafts: messageId -> {conversationId, chunks, text}
        self.drafts: Dict[str, Dict[str, Any]] = {}
        # Durable messages: messageId -> {conversationId, revisions: {rev: {...}}, final: bool, artifacts: ...}
        self.messages: Dict[str, Dict[str, Any]] = {}
        # Durable write-op idempotency table: (agentId, idempotencyKey) -> {status, op, result}
        self.ops: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self.ops_by_key: Dict[str, Dict[str, Any]] = {}
        # Telemetry observations (non-durable)
        self.telemetry_frames: List[Dict[str, Any]] = []
        # Full wire audit log per sessionId
        self.received_upstream_frames: Dict[str, List[Dict[str, Any]]] = {}

        # Fault injection hooks (for offline conformance verification)
        self.drop_next_settle_response: bool = False
        self.defer_rules: List[Dict[str, Any]] = []  # {type, code, retryAfterMs, http429}
        self.reset_next_stream_for_session: set = set()

        self._server: Optional[_ReferenceHTTPServer] = None
        self._server_thread: Optional[threading.Thread] = None
        self._expiry_thread: Optional[threading.Thread] = None
        self.port: int = 0

    def _record_durable(self, reason: str) -> None:
        self.durable_writes += 1
        self.durable_log.append(reason)

    def start(self) -> int:
        hub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: Any) -> None:
                pass

            def _send_json(self, status: int, body: Any, extra_headers: Optional[Dict[str, str]] = None) -> None:
                payload = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                if extra_headers:
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(payload)

            def _authenticate(self) -> Optional[str]:
                auth = self.headers.get("Authorization", "")
                if not auth.startswith("Bearer "):
                    self._send_json(401, {"error": {"code": "unauthorized"}})
                    return None
                token = auth[7:]
                with hub.lock:
                    if token not in hub.hosts:
                        self._send_json(401, {"error": {"code": "unauthorized"}})
                        return None
                return token

            def do_POST(self) -> None:
                path = urlsplit(self.path).path
                if path != "/api/v2/machine/up":
                    self._send_json(404, {"error": {"code": "not_found"}})
                    return
                token = self._authenticate()
                if token is None:
                    return
                length = int(self.headers.get("Content-Length", "0"))
                if length < 0 or length > MAX_FRAME_BYTES * 2:
                    self._send_json(413, {"error": {"code": "too_large"}})
                    return
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    text = raw.decode("utf-8")
                    req_body = json.loads(text)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._send_json(400, {"error": {"code": "bad_frame"}})
                    return
                session_header = self.headers.get("X-Nilo-Session")
                status, reply, extra_headers, drop_response = hub.handle_upstream_post(
                    token, session_header, req_body, wire_text=text
                )
                if drop_response:
                    # Simulate network drop after durable Hub application
                    self.close_connection = True
                    return
                self._send_json(status, reply, extra_headers)

            def do_GET(self) -> None:
                path = urlsplit(self.path).path
                token = self._authenticate()
                if token is None:
                    return
                if path == "/api/v2/machine/stream":
                    self._handle_stream(token)
                    return
                if path.startswith("/api/v2/machine/config/"):
                    parts = path.split("/")
                    if len(parts) == 7:
                        agent_id, kind = parts[5], parts[6]
                        self._handle_config_get(token, agent_id, kind)
                        return
                if path.startswith("/api/v2/machine/ops/"):
                    key = path[len("/api/v2/machine/ops/"):]
                    status, body = hub.handle_op_lookup(token, key)
                    self._send_json(status, body)
                    return
                self._send_json(404, {"error": {"code": "not_found"}})

            def _handle_config_get(self, token: str, agent_id: str, kind: str) -> None:
                if_none_match = self.headers.get("If-None-Match")
                status, body, etag = hub.handle_config_fetch(token, agent_id, kind, if_none_match)
                if status == 304:
                    self.send_response(304)
                    if etag:
                        self.send_header("ETag", etag)
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return
                headers = {"ETag": etag} if etag else None
                self._send_json(status, body, headers)

            def _handle_stream(self, token: str) -> None:
                session_id = self.headers.get("X-Nilo-Session")
                last_event_raw = self.headers.get("Last-Event-ID", "0")
                try:
                    cursor = int(last_event_raw)
                except ValueError:
                    cursor = 0
                with hub.lock:
                    host = hub.hosts[token]
                    reset_requested = session_id in hub.reset_next_stream_for_session
                    if reset_requested:
                        hub.reset_next_stream_for_session.discard(session_id)
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.send_header("Cache-Control", "no-cache")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        reset_frame = make_frame("session.reset", 1, 0, {"reason": "session_expired"})
                        chunk = f"id: 1\ndata: {json.dumps(reset_frame)}\n\n".encode("utf-8")
                        self.wfile.write(chunk)
                        self.wfile.flush()
                        return
                    if not session_id or host.get("current_session_id") != session_id:
                        self._send_json(409, {"error": {"code": "stale_session"}})
                        return
                    sess = hub.sessions[session_id]

                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()

                next_comment = time.monotonic() + hub.sse_comment_interval
                try:
                    while not hub.closed.is_set():
                        to_send: List[Dict[str, Any]] = []
                        send_comment = False
                        with hub.lock:
                            if hub.hosts[token].get("current_session_id") != session_id or not sess["active"]:
                                return
                            hub._check_expired_offers_locked()
                            hub._schedule_offers_locked(sess)
                            for f in sess["downstream"]:
                                if f["seq"] > cursor:
                                    to_send.append(f)
                            if not to_send:
                                now = time.monotonic()
                                if now >= next_comment:
                                    send_comment = True
                                    next_comment = max(now, next_comment + hub.sse_comment_interval)
                                else:
                                    wait_for = max(0.002, min(next_comment - now, 0.05))
                                    hub.cond.wait(timeout=wait_for)
                                    continue
                        if to_send:
                            for f in to_send:
                                line = f"id: {f['seq']}\ndata: {json.dumps(f)}\n\n".encode("utf-8")
                                self.wfile.write(line)
                                cursor = f["seq"]
                            self.wfile.flush()
                            next_comment = time.monotonic() + hub.sse_comment_interval
                        elif send_comment:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return

        self._server = _ReferenceHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_port
        self._server_thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self._server_thread.start()
        self._expiry_thread = threading.Thread(target=self._expiry_loop, daemon=True)
        self._expiry_thread.start()
        return self.port

    def close(self) -> None:
        self.closed.set()
        with self.lock:
            for sess in self.sessions.values():
                self._fail_pending_rpcs_locked(sess, None, "unavailable")
                sess["active"] = False
            self.cond.notify_all()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._server_thread is not None:
            self._server_thread.join(timeout=2.0)
        if self._expiry_thread is not None:
            self._expiry_thread.join(timeout=2.0)

    def _fail_pending_rpcs_locked(
        self,
        sess: Dict[str, Any],
        agent_id: Optional[str],
        code: str,
    ) -> None:
        pending = sess.get("pending_rpc") or {}
        for cid in list(pending.keys()):
            rec = pending[cid]
            if agent_id is not None and rec.get("agentId") != agent_id:
                continue
            pending.pop(cid, None)
            rec["ok"] = False
            rec["error"] = {"code": code, "message": code}
            rec["done"].set()

    def disconnect_session(self, session_id: str) -> None:
        """Terminate an active session immediately and fail its waiting RPCs."""
        with self.lock:
            sess = self.sessions.get(session_id)
            if sess is None:
                return
            sess["active"] = False
            host = self.hosts.get(sess["credential"])
            if host and host.get("current_session_id") == session_id:
                host["current_session_id"] = None
            self._fail_pending_rpcs_locked(sess, None, "unavailable")
            self.cond.notify_all()

    def call_rpc(
        self,
        credential: str,
        method: str,
        args: Dict[str, Any],
        *,
        agent_id: Optional[str] = None,
        timeout_ms: int = RPC_DEFAULT_TIMEOUT_MS,
    ) -> Dict[str, Any]:
        """Issue an in-memory Hub -> host rpc.call and wait for rpc.result or failure."""
        call_id = str(uuid.uuid4())
        budget_ms = max(1, int(timeout_ms))
        done = threading.Event()
        rec: Dict[str, Any] = {
            "callId": call_id,
            "agentId": agent_id,
            "done": done,
            "ok": False,
            "result": None,
            "error": {"code": "unavailable", "message": "unavailable"},
        }
        with self.lock:
            host = self.hosts.get(credential)
            sid = host.get("current_session_id") if host else None
            sess = self.sessions.get(sid) if sid else None
            if sess is None or not sess["active"]:
                return {"ok": False, "error": {"code": "unavailable", "message": "session disconnected"}}
            if agent_id is not None and agent_id not in sess["accepted_agents"]:
                return {"ok": False, "error": {"code": "unavailable", "message": "agent unavailable"}}
            if method not in sess.get("rpc_methods", ()):
                return {"ok": False, "error": {"code": "unavailable", "message": "method not declared"}}
            pending = sess.setdefault("pending_rpc", {})
            if len(pending) >= RPC_MAX_CONCURRENT:
                return {"ok": False, "error": {"code": "unavailable", "message": "too many concurrent rpc calls"}}
            pending[call_id] = rec
            self._emit_downstream_locked(
                sess,
                "rpc.call",
                {"callId": call_id, "method": method, "args": copy.deepcopy(args), "timeoutMs": budget_ms},
                agent_id=agent_id,
            )
            self.cond.notify_all()
        if not done.wait(timeout=budget_ms / 1000.0):
            with self.lock:
                if sess.get("pending_rpc", {}).pop(call_id, None) is not None:
                    return {"ok": False, "error": {"code": "timeout", "message": "rpc timed out"}}
        if rec["ok"]:
            return {"ok": True, "result": copy.deepcopy(rec["result"])}
        return {"ok": False, "error": copy.deepcopy(rec["error"])}

    def _expiry_loop(self) -> None:
        while not self.closed.wait(0.02):
            with self.lock:
                if self._check_expired_offers_locked():
                    self.cond.notify_all()

    # -- Provisioning & mutation helpers (test setup) --

    def register_host(self, credential: Optional[str] = None) -> str:
        token = credential or ("fixture-" + uuid.uuid4().hex)
        with self.lock:
            self.hosts[token] = {
                "credential": token,
                "epoch": 0,
                "current_session_id": None,
                "last_host_id": None,
                "agent_ids": [],
            }
        return token

    def register_agent(
        self,
        credential: str,
        agent_id: Optional[str] = None,
        declaration: Optional[Dict[str, Any]] = None,
        configs: Optional[Dict[str, Tuple[int, Any]]] = None,
    ) -> Dict[str, Any]:
        aid = agent_id or str(uuid.uuid4())
        decl = copy.deepcopy(declaration or sample_declaration())
        with self.lock:
            host = self.hosts[credential]
            if aid not in host["agent_ids"]:
                host["agent_ids"].append(aid)
            config_docs: Dict[str, Dict[str, Any]] = {
                "declaration": {"version": 1, "body": copy.deepcopy(decl)},
            }
            if configs:
                for kind, (ver, body) in configs.items():
                    config_docs[kind] = {"version": ver, "body": copy.deepcopy(body)}
            self.agents[aid] = {
                "agentId": aid,
                "credential": credential,
                "declaration": decl,
                "configs": config_docs,
                "work_queue": [],
                "revoked": False,
            }
            return {
                "agentId": aid,
                "instanceId": str(uuid.uuid4()),
                "declaration": copy.deepcopy(decl),
                "ready": True,
                "config": {},
                "credits": {"delivery": 8, "control": 16, "runtime": 8, "interaction": 8},
                "unsettled": [],
            }

    def enqueue_work(
        self,
        agent_id: str,
        *,
        kind: str = "chat.message",
        channel: str = "delivery",
        data: Optional[Dict[str, Any]] = None,
        conversation_id: Optional[str] = None,
        offer_ttl: Optional[float] = None,
        work_id: Optional[str] = None,
        claim_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        wid = work_id or str(uuid.uuid4())
        ckey = claim_key or ("claim-" + uuid.uuid4().hex)
        payload_data = copy.deepcopy(data if data is not None else {"text": "conformance work"})
        conv_id = conversation_id or str(uuid.uuid4())
        digest = compute_work_digest(kind, payload_data)
        with self.lock:
            agent = self.agents[agent_id]
            item = {
                "workId": wid,
                "claimKey": ckey,
                "agentId": agent_id,
                "kind": kind,
                "channel": channel,
                "conversationId": conv_id,
                "digest": digest,
                "data": payload_data,
                "state": "queued",
                "offer_ttl": offer_ttl if offer_ttl is not None else self.default_offer_ttl,
                "offer_deadline": None,
                "permit_epoch": None,
                "settlement_content": None,
                "outcome": None,
                "offers_sent": 0,
            }
            self.works[wid] = item
            self.claims[ckey] = wid
            agent["work_queue"].append(wid)
            self._record_durable(f"work.enqueue:{wid}")
            host = self.hosts[agent["credential"]]
            cur = host.get("current_session_id")
            if cur and cur in self.sessions:
                self._schedule_offers_locked(self.sessions[cur])
            self.cond.notify_all()
            return copy.deepcopy(item)

    def update_config(self, agent_id: str, kind: str, body: Any, *, version: Optional[int] = None) -> int:
        with self.lock:
            agent = self.agents[agent_id]
            prev = agent["configs"].get(kind, {}).get("version", 0)
            new_ver = version if version is not None else prev + 1
            agent["configs"][kind] = {"version": new_ver, "body": copy.deepcopy(body)}
            self._record_durable(f"config.update:{agent_id}:{kind}:v{new_ver}")
            host = self.hosts[agent["credential"]]
            cur = host.get("current_session_id")
            if cur and cur in self.sessions:
                sess = self.sessions[cur]
                if agent_id in sess["accepted_agents"]:
                    self._push_config_frame_locked(sess, agent_id, kind, new_ver, body)
                    self.cond.notify_all()
            return new_ver

    def add_defer_rule(
        self,
        frame_type: str,
        *,
        retry_after_ms: int = 80,
        code: str = "rate_limited",
        http_429: bool = False,
    ) -> None:
        with self.lock:
            self.defer_rules.append({
                "type": frame_type,
                "code": code,
                "retryAfterMs": retry_after_ms,
                "http429": http_429,
            })

    # -- Internal Hub protocol mechanics --

    def _emit_downstream_locked(
        self,
        sess: Dict[str, Any],
        kind: str,
        payload: Dict[str, Any],
        agent_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        sess["down_seq"] += 1
        f = make_frame(kind, sess["down_seq"], sess["last_up_seq"], payload, agent_id=agent_id)
        sess["downstream"].append(f)
        return f

    def _push_config_frame_locked(
        self,
        sess: Dict[str, Any],
        agent_id: str,
        kind: str,
        version: int,
        body: Any,
    ) -> None:
        encoded = json.dumps(body).encode("utf-8")
        if len(encoded) > LARGE_CONFIG_THRESHOLD_BYTES:
            self._emit_downstream_locked(
                sess,
                "config.changed",
                {"agentId": agent_id, "kind": kind, "version": version},
                agent_id=agent_id,
            )
        else:
            self._emit_downstream_locked(
                sess,
                "config.set",
                {"agentId": agent_id, "kind": kind, "version": version, "body": copy.deepcopy(body)},
                agent_id=agent_id,
            )

    def _check_expired_offers_locked(self) -> bool:
        now = time.time()
        changed = False
        for item in self.works.values():
            if item["state"] == "offered" and item["offer_deadline"] is not None and now >= item["offer_deadline"]:
                item["state"] = "queued"
                item["offer_deadline"] = None
                agent = self.agents[item["agentId"]]
                if item["workId"] not in agent["work_queue"]:
                    agent["work_queue"].insert(0, item["workId"])
                host = self.hosts[agent["credential"]]
                cur = host.get("current_session_id")
                if cur and cur in self.sessions:
                    sess = self.sessions[cur]
                    # Restore credit consumed by the unreceipted expired offer
                    credits = sess["credits"].get(item["agentId"])
                    if credits is not None:
                        ch = item["channel"]
                        credits[ch] = credits.get(ch, 0) + 1
                    self._schedule_offers_locked(sess)
                changed = True
        return changed

    def _schedule_offers_locked(self, sess: Dict[str, Any]) -> None:
        if not sess["active"]:
            return
        agent_order: List[str] = list(sess["accepted_agents"])
        if not agent_order:
            return
        n = len(agent_order)
        while True:
            progressed = False
            start_idx = sess["rr_cursor"] % n
            for offset in range(n):
                idx = (start_idx + offset) % n
                aid = agent_order[idx]
                agent = self.agents[aid]
                credits = sess["credits"].setdefault(aid, {})
                picked_idx = None
                allowed_kinds = sess.get("work_kinds", {}).get(aid, DEFAULT_WORK_KINDS)
                for q_idx, wid in enumerate(agent["work_queue"]):
                    item = self.works[wid]
                    if item["state"] != "queued":
                        continue
                    if item["kind"] not in allowed_kinds:
                        continue
                    if credits.get(item["channel"], 0) > 0:
                        picked_idx = q_idx
                        break
                if picked_idx is None:
                    continue
                wid = agent["work_queue"].pop(picked_idx)
                item = self.works[wid]
                credits[item["channel"]] -= 1
                deadline = time.time() + item["offer_ttl"]
                item["state"] = "offered"
                item["offer_deadline"] = deadline
                item["permit_epoch"] = sess["epoch"]
                item["offers_sent"] += 1
                payload = {
                    "workId": item["workId"],
                    "claimKey": item["claimKey"],
                    "kind": item["kind"],
                    "channel": item["channel"],
                    "conversationId": item["conversationId"],
                    "offerDeadline": _format_iso_utc(deadline),
                    "permitEpoch": sess["epoch"],
                    "digest": item["digest"],
                    "data": copy.deepcopy(item["data"]),
                }
                self._emit_downstream_locked(sess, "work.offer", payload, agent_id=aid)
                sess["rr_cursor"] = (idx + 1) % n
                progressed = True
                break
            if not progressed:
                break

    def _reconcile_entries_locked(
        self,
        agent_id: str,
        unsettled: Sequence[Dict[str, Any]],
        new_epoch: int,
    ) -> List[Dict[str, Any]]:
        verdicts: List[Dict[str, Any]] = []
        for entry in unsettled:
            wid = entry.get("workId")
            ckey = entry.get("claimKey")
            item = self.works.get(wid) if wid else None
            if item is None or item["agentId"] != agent_id or item["claimKey"] != ckey:
                verdicts.append({"workId": wid, "claimKey": ckey, "verdict": "settled"})
                continue
            if item["state"] in ("completed", "failed", "unknown"):
                verdicts.append({"workId": wid, "claimKey": ckey, "verdict": "settled"})
            elif item["state"] == "cancelled":
                verdicts.append({"workId": wid, "claimKey": ckey, "verdict": "cancel"})
            elif item["state"] == "running":
                item["permit_epoch"] = new_epoch
                verdicts.append({"workId": wid, "claimKey": ckey, "verdict": "continue"})
            elif item["state"] == "received":
                item["permit_epoch"] = new_epoch
                verdicts.append({"workId": wid, "claimKey": ckey, "verdict": "permit"})
            else:
                verdicts.append({"workId": wid, "claimKey": ckey, "verdict": "cancel"})
        return verdicts

    def _admit_agent_locked(
        self,
        token: str,
        sess: Dict[str, Any],
        agent_desc: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        aid = agent_desc.get("agentId")
        reg = self.agents.get(aid)
        if reg is None or reg["credential"] != token:
            return {"agentId": aid, "accepted": False, "code": "token_revoked"}, []
        if reg.get("revoked"):
            return {"agentId": aid, "accepted": False, "code": "token_revoked"}, []
        decl = agent_desc.get("declaration")
        if decl != reg["declaration"]:
            return {"agentId": aid, "accepted": False, "code": "approval_mismatch"}, []

        if aid not in sess["accepted_agents"]:
            sess["accepted_agents"].append(aid)
        credits = dict(agent_desc.get("credits") or {})
        sess["credits"][aid] = {
            "delivery": int(credits.get("delivery", 0)),
            "control": int(credits.get("control", 0)),
            "runtime": int(credits.get("runtime", 0)),
            "interaction": int(credits.get("interaction", 0)),
        }
        sess["agent_instances"][aid] = agent_desc.get("instanceId")
        raw_kinds = agent_desc.get("workKinds") or []
        accepted_control_kinds = [
            k for k in raw_kinds
            if isinstance(k, str) and k in SUPPORTED_CONTROL_WORK_KINDS
        ]
        # Preserve deterministic order without duplicates
        seen_k: set = set()
        dedup_control_kinds: List[str] = []
        for k in accepted_control_kinds:
            if k not in seen_k:
                seen_k.add(k)
                dedup_control_kinds.append(k)
        sess.setdefault("work_kinds", {})[aid] = DEFAULT_WORK_KINDS | set(dedup_control_kinds)
        claim_scoped_ack = bool(agent_desc.get("claimScopedAck"))
        if claim_scoped_ack:
            reg["claim_scoped_ack"] = True

        # Reconcile unsettled ledger entries
        reconcile = self._reconcile_entries_locked(aid, agent_desc.get("unsettled") or [], sess["epoch"])

        # Push catch-up configs for any kind whose version > hello.config[kind]
        reported_cfg = agent_desc.get("config") or {}
        for kind, doc in sorted(reg["configs"].items()):
            reported_ver = int(reported_cfg.get(kind, 0) or 0)
            if doc["version"] > reported_ver:
                self._push_config_frame_locked(sess, aid, kind, doc["version"], doc["body"])

        admission: Dict[str, Any] = {"agentId": aid, "accepted": True}
        if dedup_control_kinds:
            admission["workKinds"] = dedup_control_kinds
        if claim_scoped_ack:
            admission["claimScopedAck"] = True
        return admission, reconcile

    def handle_config_fetch(
        self,
        token: str,
        agent_id: str,
        kind: str,
        if_none_match: Optional[str],
    ) -> Tuple[int, Any, Optional[str]]:
        with self.lock:
            reg = self.agents.get(agent_id)
            if reg is None or reg["credential"] != token:
                return 404, {"error": {"code": "not_found"}}, None
            doc = reg["configs"].get(kind)
            if doc is None:
                return 404, {"error": {"code": "not_found"}}, None
            etag = f'"v{doc["version"]}"'
            if if_none_match == etag:
                return 304, None, etag
            return 200, {"agentId": agent_id, "kind": kind, "version": doc["version"], "body": copy.deepcopy(doc["body"])}, etag

    def handle_op_lookup(self, token: str, key: str) -> Tuple[int, Dict[str, Any]]:
        with self.lock:
            rec = self.ops_by_key.get(key)
            if rec is None or rec["credential"] != token:
                return 200, {"status": "unknown"}
            return 200, {"status": rec["status"], "result": copy.deepcopy(rec["result"])}

    def handle_upstream_post(
        self,
        token: str,
        session_header: Optional[str],
        req_body: Dict[str, Any],
        *,
        wire_text: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any], Optional[Dict[str, str]], bool]:
        frames = req_body.get("frames") if isinstance(req_body, dict) else None
        if not isinstance(frames, list) or not all(isinstance(f, dict) for f in frames):
            return 400, {"error": {"code": "bad_frame"}}, None, False
        # Direct, in-memory fixture calls use the reference host's encoding.
        if wire_text is None:
            wire_text = _wire_json(req_body).decode("utf-8")
        sizes = _upstream_sizes(wire_text, frames)

        with self.lock:
            host = self.hosts[token]

            # Headerless hello establishes a new session & fences the old one
            if session_header is None:
                if len(frames) != 1 or frames[0].get("type") != "hello":
                    return 400, {"error": {"code": "bad_frame"}}, None, False
                if sizes[0][0] > MAX_FRAME_BYTES:
                    return 413, {"error": {"code": "too_large"}}, None, False
                hello_frame = frames[0]
                if hello_frame.get("v") != 2 or hello_frame.get("seq") != 1:
                    return 400, {"error": {"code": "bad_frame"}}, None, False
                payload = hello_frame.get("payload") or {}
                prev_sid = host.get("current_session_id")
                if prev_sid and prev_sid in self.sessions:
                    self.sessions[prev_sid]["active"] = False
                    self._fail_pending_rpcs_locked(self.sessions[prev_sid], None, "unavailable")
                    # Return unreceipted offers from the ended session to the queue (preserving claimKey)
                    for aid in host["agent_ids"]:
                        reg = self.agents.get(aid)
                        if not reg:
                            continue
                        for wid, item in self.works.items():
                            if item["agentId"] == aid and item["state"] == "offered":
                                item["state"] = "queued"
                                item["offer_deadline"] = None
                                if wid not in reg["work_queue"]:
                                    reg["work_queue"].insert(0, wid)
                host["epoch"] += 1
                host["last_host_id"] = payload.get("hostId")
                sid = str(uuid.uuid4())
                raw_rpc_methods = payload.get("rpcMethods") or []
                rpc_methods = [m for m in raw_rpc_methods if isinstance(m, str) and m] if isinstance(raw_rpc_methods, list) else []
                sess: Dict[str, Any] = {
                    "sessionId": sid,
                    "epoch": host["epoch"],
                    "credential": token,
                    "active": True,
                    "last_up_seq": 1,
                    "down_seq": 1,  # seq=1 is inline welcome
                    "downstream": [],
                    "accepted_agents": [],
                    "agent_instances": {},
                    "work_kinds": {},
                    "rpc_methods": rpc_methods,
                    "pending_rpc": {},
                    "credits": {},
                    "rr_cursor": 0,
                }
                self.sessions[sid] = sess
                self.received_upstream_frames[sid] = [copy.deepcopy(hello_frame)]
                host["current_session_id"] = sid

                agent_results: List[Dict[str, Any]] = []
                reconcile_all: List[Dict[str, Any]] = []
                for agent_desc in payload.get("agents") or []:
                    res, rec = self._admit_agent_locked(token, sess, agent_desc)
                    agent_results.append(res)
                    reconcile_all.extend(rec)

                self._schedule_offers_locked(sess)
                welcome = make_frame(
                    "welcome",
                    1,
                    1,
                    {
                        "sessionId": sid,
                        "sessionEpoch": sess["epoch"],
                        "maxFrameBytes": MAX_FRAME_BYTES,
                        "features": list(REFERENCE_FEATURES),
                        "agents": agent_results,
                        "reconcile": reconcile_all,
                    },
                )
                self.cond.notify_all()
                return 200, {"ack": 1, "frames": [welcome]}, None, False

            # Session-fenced request (including empty keepalive)
            if host.get("current_session_id") != session_header or session_header not in self.sessions:
                return 409, {"error": {"code": "stale_session"}}, None, False
            sess = self.sessions[session_header]
            if not sess["active"]:
                return 409, {"error": {"code": "stale_session"}}, None, False

            # Empty keepalive: zero durable writes
            if not frames:
                return 200, {"ack": sess["last_up_seq"], "frames": []}, None, False

            # Whole-batch HTTP 429 deferral rule check on first unprocessed frame
            first_type = frames[0].get("type")
            for idx, rule in enumerate(self.defer_rules):
                if rule["type"] == first_type and rule.get("http429"):
                    self.defer_rules.pop(idx)
                    retry_s = max(0.05, rule["retryAfterMs"] / 1000.0)
                    return (
                        429,
                        {"error": {"code": "rate_limited", "retryAfterMs": rule["retryAfterMs"]}},
                        {"Retry-After": f"{retry_s:.3f}"},
                        False,
                    )

            inline_frames: List[Dict[str, Any]] = []
            drop_response = False

            for f, (frame_size, result_size) in zip(frames, sizes):
                seq = f.get("seq")
                if not isinstance(seq, int) or seq < 1:
                    inline_frames.append(self._inline_error(sess, "bad_frame", seq))
                    continue
                if seq <= sess["last_up_seq"]:
                    # Already processed; ignore duplicate seq per §3.1
                    continue

                ftype = f.get("type")
                # Check injected deferral rules BEFORE applying frame
                deferred_rule = None
                for idx, rule in enumerate(self.defer_rules):
                    if rule["type"] == ftype and not rule.get("http429"):
                        deferred_rule = self.defer_rules.pop(idx)
                        break
                if deferred_rule is not None:
                    # §3.4: Stop at this frame; ack is seq - 1; return inline error with retryAfterMs
                    inline_frames.append(
                        make_frame(
                            "error",
                            0,
                            sess["last_up_seq"],
                            {
                                "code": deferred_rule["code"],
                                "message": "deferred",
                                "refSeq": seq,
                                "refType": ftype,
                                "retryAfterMs": deferred_rule["retryAfterMs"],
                            },
                            agent_id=f.get("agentId"),
                        )
                    )
                    break

                # Check oversized frame
                if frame_size > MAX_FRAME_BYTES:
                    sess["last_up_seq"] = seq
                    inline_frames.append(self._inline_error(sess, "too_large", seq, ftype, f.get("agentId")))
                    continue

                self.received_upstream_frames.setdefault(sess["sessionId"], []).append(copy.deepcopy(f))
                out, dropped = self._apply_frame_locked(token, sess, f, result_size)
                sess["last_up_seq"] = seq
                inline_frames.extend(out)
                if dropped:
                    drop_response = True

            self._schedule_offers_locked(sess)
            self.cond.notify_all()
            return 200, {"ack": sess["last_up_seq"], "frames": inline_frames}, None, drop_response

    def _inline_error(
        self,
        sess: Dict[str, Any],
        code: str,
        ref_seq: Any,
        ref_type: Optional[str] = None,
        agent_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"code": code, "message": code, "refSeq": ref_seq}
        if ref_type:
            payload["refType"] = ref_type
        return make_frame("error", 0, sess["last_up_seq"], payload, agent_id=agent_id)

    def _apply_frame_locked(
        self,
        token: str,
        sess: Dict[str, Any],
        f: Dict[str, Any],
        result_size: int,
    ) -> Tuple[List[Dict[str, Any]], bool]:
        ftype = f.get("type")
        seq = f["seq"]
        aid = f.get("agentId")
        payload = f.get("payload")
        if not isinstance(payload, dict):
            return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False

        if ftype == "agent.attach":
            res, reconcile = self._admit_agent_locked(token, sess, payload)
            attached_payload: Dict[str, Any] = {
                "agentId": payload.get("agentId"),
                "accepted": res["accepted"],
                "reconcile": reconcile,
            }
            for extra_key in ("code", "workKinds", "claimScopedAck"):
                if extra_key in res:
                    attached_payload[extra_key] = res[extra_key]
            reply = make_frame(
                "agent.attached",
                0,
                seq,
                attached_payload,
                agent_id=payload.get("agentId"),
            )
            return [reply], False

        if ftype == "agent.detach":
            target_aid = payload.get("agentId") or aid
            if target_aid in sess["accepted_agents"]:
                sess["accepted_agents"].remove(target_aid)
            sess["credits"].pop(target_aid, None)
            sess.get("work_kinds", {}).pop(target_aid, None)
            if target_aid is not None:
                self._fail_pending_rpcs_locked(sess, target_aid, "unavailable")
                for state_key in [k for k in self.states if k[0] == target_aid]:
                    self.states.pop(state_key, None)
            return [], False

        if ftype == "rpc.result":
            if aid is not None and aid not in sess["accepted_agents"]:
                return [self._inline_error(sess, "agent_unavailable", seq, ftype, aid)], False
            cid = payload.get("callId")
            ok_val = payload.get("ok")
            if not isinstance(cid, str) or not _is_valid_uuid(cid) or not isinstance(ok_val, bool):
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            pending = sess.get("pending_rpc") or {}
            rec = pending.get(cid)
            if rec is None:
                # Late or unknown rpc.result is silently discarded (zero writes).
                return [], False
            if rec.get("agentId") != aid:
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            pending.pop(cid, None)
            if not ok_val:
                err_obj = payload.get("error")
                code = err_obj.get("code", "failed") if isinstance(err_obj, dict) else "failed"
                rec["ok"] = False
                rec["error"] = {"code": code, "message": code}
            else:
                result_val = payload.get("result")
                if result_size > RPC_MAX_RESULT_BYTES:
                    rec["ok"] = False
                    rec["error"] = {"code": "too_large", "message": "too_large"}
                else:
                    rec["ok"] = True
                    rec["result"] = copy.deepcopy(result_val)
            rec["done"].set()
            return [], False

        if ftype == "telemetry":
            # Non-durable
            self.telemetry_frames.append(copy.deepcopy(f))
            return [], False

        # Agent-scoped frames require an admitted agent
        if aid is not None and aid not in sess["accepted_agents"] and ftype in (
            "work.receipt", "work.start", "work.settle", "credit.grant",
            "config.applied", "state.set", "state.clear", "draft.delta",
            "message.commit", "op.call",
        ):
            return [self._inline_error(sess, "agent_unavailable", seq, ftype, aid)], False

        if ftype == "work.receipt":
            wid = payload.get("workId")
            ckey = payload.get("claimKey")
            outcome = payload.get("outcome")
            item = self.works.get(wid) if wid else None
            if item is None or item["claimKey"] != ckey or item["agentId"] != aid:
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            if outcome == "rejected":
                item["state"] = "failed"
                item["outcome"] = "failed"
                item["offer_deadline"] = None
                self._record_durable(f"work.rejected:{wid}")
                return [], False
            if outcome != "received":
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            if item["state"] in ("offered", "queued"):
                item["state"] = "received"
                item["offer_deadline"] = None
                self._record_durable(f"work.receipt:{wid}")
            return [], False

        if ftype == "work.start":
            wid = payload.get("workId")
            ckey = payload.get("claimKey")
            item = self.works.get(wid) if wid else None
            if item is None or item["claimKey"] != ckey or item["agentId"] != aid:
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            if item["state"] in ("offered", "received"):
                item["state"] = "running"
                item["offer_deadline"] = None
                self._record_durable(f"work.start:{wid}")
            return [], False

        if ftype == "work.settle":
            wid = payload.get("workId")
            ckey = payload.get("claimKey")
            outcome = payload.get("outcome")
            item = self.works.get(wid) if wid else None
            if item is None or item["agentId"] != aid or outcome not in ("completed", "failed", "unknown"):
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            if item["claimKey"] != ckey:
                status = "fenced"
            else:
                content = _canonical_settlement_content(payload)
                if item["settlement_content"] is None:
                    item["settlement_content"] = content
                    item["state"] = outcome
                    item["outcome"] = outcome
                    item["offer_deadline"] = None
                    self._record_durable(f"work.settle:{wid}:{outcome}")
                    status = "ok"
                elif item["settlement_content"] == content:
                    status = "duplicate"
                else:
                    # §5.3: same claimKey, different settlement content -> conflict & quarantine as unknown
                    item["state"] = "unknown"
                    item["outcome"] = "unknown"
                    self._record_durable(f"work.conflict:{wid}")
                    status = "conflict"
            reply = make_frame(
                "work.settled",
                0,
                seq,
                {"workId": wid, "claimKey": ckey, "status": status},
                agent_id=aid,
            )
            drop = False
            if self.drop_next_settle_response and status == "ok":
                self.drop_next_settle_response = False
                drop = True
            return [reply], drop

        if ftype == "credit.grant":
            channel = payload.get("channel")
            delta = payload.get("delta")
            if channel not in ("delivery", "control", "runtime", "interaction") or not isinstance(delta, int) or delta < 1:
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            sess["credits"].setdefault(aid, {})[channel] = sess["credits"].get(aid, {}).get(channel, 0) + delta
            return [], False

        if ftype == "config.applied":
            kind = payload.get("kind")
            version = payload.get("version")
            if not kind or not isinstance(version, int):
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            return [], False

        if ftype == "state.set":
            if self.limited_output_profile:
                return [self._inline_error(sess, "unknown_type", seq, ftype, aid)], False
            key = payload.get("key")
            rev = payload.get("rev")
            if not isinstance(key, str) or not isinstance(rev, int) or rev < 1 or "value" not in payload:
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            if key.startswith("background:") and not _validate_background_state_value(key, payload["value"]):
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            state_key = (aid, key)
            prev = self.states.get(state_key)
            if prev is None or rev > prev["rev"]:
                self.states[state_key] = {"value": copy.deepcopy(payload["value"]), "rev": rev}
            # Non-durable: zero durable writes
            return [], False

        if ftype == "state.clear":
            if self.limited_output_profile:
                return [self._inline_error(sess, "unknown_type", seq, ftype, aid)], False
            key = payload.get("key")
            if not isinstance(key, str):
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            self.states.pop((aid, key), None)
            return [], False

        if ftype == "draft.delta":
            if self.limited_output_profile:
                return [self._inline_error(sess, "unknown_type", seq, ftype, aid)], False
            mid = payload.get("messageId")
            cid = payload.get("conversationId")
            offset = payload.get("offset")
            text = payload.get("text")
            if not mid or not cid or not isinstance(offset, int) or offset < 0 or not isinstance(text, str):
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            draft = self.drafts.setdefault(mid, {"conversationId": cid, "chunks": [], "text": ""})
            draft["chunks"].append({"offset": offset, "text": text})
            if offset == len(draft["text"]):
                draft["text"] += text
            elif offset < len(draft["text"]):
                # Append-only retry overlap
                pass
            else:
                draft["text"] += text
            # Non-durable: zero durable writes
            return [], False

        if ftype == "message.commit":
            if self.limited_output_profile:
                return [self._inline_error(sess, "unknown_type", seq, ftype, aid)], False
            mid = payload.get("messageId")
            cid = payload.get("conversationId")
            revision = payload.get("revision")
            final = payload.get("final")
            body = payload.get("body")
            work_id_raw = payload.get("workId")
            claim_key_raw = payload.get("claimKey")
            if not mid or not cid or not isinstance(revision, int) or revision < 1 or not isinstance(final, bool) or not isinstance(body, dict):
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            if work_id_raw is not None and not isinstance(work_id_raw, str):
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            if claim_key_raw is not None and not isinstance(claim_key_raw, str):
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            work_id = work_id_raw or ""
            claim_key = claim_key_raw or ""
            if work_id and not _is_valid_uuid(work_id):
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            if claim_key and (not work_id or not _is_valid_uuid(claim_key)):
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            msg = self.messages.get(mid)
            canonical_body = _canonical_json(body)
            if msg is not None and revision in msg["revisions"]:
                existing = msg["revisions"][revision]
                if (
                    existing["canonical_body"] == canonical_body
                    and existing["final"] == final
                    and existing.get("workId", "") == work_id
                    and existing.get("claimKey", "") == claim_key
                ):
                    # Idempotent replay: zero additional durable writes
                    return [], False
                # Conflicting replay on write-once artifact metadata, correlation, or body
                return [self._inline_error(sess, "conflict", seq, ftype, aid)], False
            if msg is not None and "attachmentArtifacts" in body and msg.get("artifacts") is not None:
                if _canonical_json(body["attachmentArtifacts"]) != msg["artifacts"]:
                    return [self._inline_error(sess, "conflict", seq, ftype, aid)], False
            if msg is None:
                msg = {
                    "messageId": mid,
                    "conversationId": cid,
                    "agentId": aid,
                    "revisions": {},
                    "final": False,
                    "artifacts": None,
                    "commit_count": 0,
                }
                self.messages[mid] = msg
            msg["revisions"][revision] = {
                "revision": revision,
                "final": final,
                "body": copy.deepcopy(body),
                "canonical_body": canonical_body,
                "workId": work_id,
                "claimKey": claim_key,
            }
            if "attachmentArtifacts" in body:
                msg["artifacts"] = _canonical_json(body["attachmentArtifacts"])
            if final:
                msg["final"] = True
            msg["commit_count"] += 1
            self._record_durable(f"message.commit:{mid}:r{revision}")
            return [], False

        if ftype == "op.call":
            call_id = payload.get("callId")
            op_name = payload.get("op")
            args = payload.get("args")
            if not call_id or not op_name or not isinstance(args, dict):
                return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
            if op_name == "capability.resolve":
                return [self._op_error(seq, aid, call_id, "unavailable", "operation unavailable", False)], False
            if op_name in RETIRED_MIRROR_OPS:
                idem_key = payload.get("idempotencyKey")
                if not isinstance(idem_key, str) or not idem_key:
                    return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
                return [self._op_error(seq, aid, call_id, "unavailable", "mirror-sync writes are retired from NCP 2.0", False)], False
            if op_name in REPORT_OPS:
                if "idempotencyKey" in payload and payload.get("idempotencyKey") is not None:
                    return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
                if op_name in self.unimplemented_ops:
                    return [self._op_error(seq, aid, call_id, "unavailable", "operation unavailable", False)], False
                # Unrecorded report op: latest wins, no machine_operations record persisted.
                result = self._execute_report_op_locked(aid, op_name, args)
                return [self._op_ok(seq, aid, call_id, result)], False
            if op_name not in WRITE_OPS and op_name not in READ_OPS:
                return [self._op_error(seq, aid, call_id, "unknown_op", "unknown operation", False)], False
            if op_name in self.unimplemented_ops or (self.limited_output_profile and op_name in WRITE_OPS):
                return [self._op_error(seq, aid, call_id, "unavailable", "operation unavailable", False)], False
            if op_name in READ_OPS:
                if "idempotencyKey" in payload and payload.get("idempotencyKey") is not None:
                    return [self._inline_error(sess, "bad_frame", seq, ftype, aid)], False
                # Non-durable read op: zero durable writes
                result = self._execute_read_op_locked(aid, op_name, args)
                return [self._op_ok(seq, aid, call_id, result)], False
            # Write op requires idempotencyKey
            idem_key = payload.get("idempotencyKey")
            if not isinstance(idem_key, str) or not idem_key:
                return [self._op_error(seq, aid, call_id, "bad_frame", "idempotencyKey required for write op", False)], False
            op_key = (aid, idem_key)
            existing = self.ops.get(op_key)
            if existing is not None:
                return [self._op_ok(seq, aid, call_id, copy.deepcopy(existing["result"]))], False
            result = self._execute_write_op_locked(token, aid, op_name, args)
            rec = {"status": "done", "op": op_name, "credential": token, "result": copy.deepcopy(result)}
            self.ops[op_key] = rec
            self.ops_by_key[idem_key] = rec
            self._record_durable(f"op.write:{op_name}:{idem_key}")
            return [self._op_ok(seq, aid, call_id, result)], False

        # Unknown frame type: permanent rejection (§3.1, §3.4)
        return [self._inline_error(sess, "unknown_type", seq, ftype, aid)], False

    def _op_ok(self, seq: int, agent_id: Optional[str], call_id: str, result: Dict[str, Any]) -> Dict[str, Any]:
        return make_frame("op.result", 0, seq, {"callId": call_id, "ok": True, "result": result}, agent_id=agent_id)

    def _op_error(
        self,
        seq: int,
        agent_id: Optional[str],
        call_id: str,
        code: str,
        message: str,
        retryable: bool,
    ) -> Dict[str, Any]:
        return make_frame(
            "op.result",
            0,
            seq,
            {"callId": call_id, "ok": False, "error": {"code": code, "message": message, "retryable": retryable}},
            agent_id=agent_id,
        )

    def _execute_read_op_locked(self, agent_id: str, op_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if op_name == "delegation.list":
            return {"items": [], "agentId": agent_id}
        if op_name == "capability.list":
            return {"capabilities": [], "resources": []}
        if op_name == "media.catalog":
            return {"models": ["fixture-image-1"], "agentId": agent_id}
        return {"op": op_name, "agentId": agent_id, "args": copy.deepcopy(args)}

    def _execute_report_op_locked(self, agent_id: str, op_name: str, args: Dict[str, Any]) -> Any:
        self.states[(agent_id, "report:" + op_name)] = {"value": copy.deepcopy(args), "rev": 1}
        if op_name == "coding.session":
            return None
        return {"ok": True, "op": op_name, "agentId": agent_id}

    def _execute_write_op_locked(self, token: str, agent_id: str, op_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if op_name == "conversation.create":
            return {"conversationId": str(uuid.uuid4()), "title": args.get("title", "")}
        if op_name == "message.create":
            return {"messageId": make_uuid7(), "conversationId": args.get("conversationId", "")}
        if op_name == "message.update":
            return {"messageId": args.get("messageId", make_uuid7()), "revision": 2, "accepted": True}
        if op_name == "question.ask":
            return {
                "questionId": str(uuid.uuid4()),
                "conversationId": args.get("conversationId", ""),
                "title": args.get("title", ""),
                "status": "pending",
            }
        if op_name == "question.resolve":
            return {
                "questionId": args.get("questionId", str(uuid.uuid4())),
                "status": "expired",
                "questions": [],
            }
        if op_name == "interaction.create":
            return {
                "interactionId": str(uuid.uuid4()),
                "conversationId": args.get("conversationId", ""),
                "messageId": make_uuid7(),
                "version": args.get("version", 1),
                "clientRequestId": args.get("clientRequestId", ""),
                "epoch": args.get("epoch", ""),
                "kind": args.get("kind", "command"),
                "title": args.get("title", ""),
                "status": "pending",
            }
        if op_name == "approval.request":
            return {"approvalId": str(uuid.uuid4()), "status": "pending"}
        if op_name == "notification.create":
            return {
                "notificationId": str(uuid.uuid4()),
                "source": "agent",
                "title": args.get("title", ""),
                "priority": args.get("priority", "normal"),
                "category": args.get("category", "info"),
            }
        if op_name == "automation.create":
            return {
                "automationId": str(uuid.uuid4()),
                "conversationId": args.get("conversationId", ""),
                "state": "active",
            }
        if op_name == "automation.cancel":
            return {
                "automationId": args.get("automationId", str(uuid.uuid4())),
                "state": "ended",
                "instruction": "",
            }
        if op_name == "delegation.create":
            return {
                "delegationId": str(uuid.uuid4()),
                "callerConversationId": args.get("callerConversationId", ""),
                "state": "submitted",
            }
        if op_name == "delegation.cancel":
            return {
                "delegationId": args.get("delegationId", str(uuid.uuid4())),
                "state": "canceled",
                "brief": {"goal": ""},
            }
        if op_name == "delegation.answer":
            return {
                "questionId": args.get("questionId", str(uuid.uuid4())),
                "status": "submitted",
            }
        if op_name == "profile.update":
            new_ver = self.update_config(agent_id, "profile", copy.deepcopy(args))
            return {"agentId": agent_id, "updated": True, "version": new_ver}
        if op_name == "native.created":
            return {
                "bindingId": str(uuid.uuid4()),
                "conversationId": args.get("conversationId", ""),
                "sessionRef": args.get("sessionRef", ""),
                "state": "pending",
            }
        if op_name == "sticker.create":
            return {"stickerId": str(uuid.uuid4()), "attachmentId": args.get("attachmentId", "")}
        if op_name in ("media.image.create", "media.speech.create"):
            return {"jobId": str(uuid.uuid4()), "clientRequestId": args.get("clientRequestId", ""), "status": "running"}
        if op_name == "capability.host_key":
            return {
                "resourceId": args.get("resourceId", str(uuid.uuid4())),
                "hostKeyState": "unconfirmed",
            }
        if op_name == "file.attach":
            return {
                "attachmentId": str(uuid.uuid4()),
                "name": args.get("name", ""),
                "mimeType": "application/octet-stream",
                "size": args.get("size", 0),
                "source": "remote",
                "agentOnline": True,
            }
        return {"id": str(uuid.uuid4()), "op": op_name}


# ---------------------------------------------------------------------------
# Reference Durable Store, Host Outbox, Streaming Writer, Core & Connector
# ---------------------------------------------------------------------------


class DurableHostStore:
    """Durable host state surviving process restarts (separate from session outbox)."""

    def __init__(self) -> None:
        self.durable_writes: int = 0
        self.ledger: Dict[str, Dict[str, Any]] = {}  # claimKey -> entry
        # Durable pending commits keyed by (messageId, revision)
        self.pending_commits: Dict[Tuple[str, int], Dict[str, Any]] = {}
        # Durable pending write ops keyed by idempotencyKey
        self.pending_write_ops: Dict[str, Dict[str, Any]] = {}
        # Cached configs per (agentId, kind) -> {version, body, etag}
        self.config_cache: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def record_ledger(self, claim_key: str, entry: Dict[str, Any]) -> None:
        self.ledger[claim_key] = copy.deepcopy(entry)
        self.durable_writes += 1

    def remove_ledger(self, claim_key: str) -> None:
        if claim_key in self.ledger:
            del self.ledger[claim_key]
            self.durable_writes += 1

    def save_pending_commit(self, agent_id: str, payload: Dict[str, Any]) -> None:
        key = (payload["messageId"], payload["revision"])
        self.pending_commits[key] = {"agentId": agent_id, "payload": copy.deepcopy(payload)}
        self.durable_writes += 1

    def ack_pending_commit(self, message_id: str, revision: int) -> None:
        self.pending_commits.pop((message_id, revision), None)

    def save_pending_write_op(self, agent_id: str, payload: Dict[str, Any]) -> None:
        key = payload["idempotencyKey"]
        self.pending_write_ops[key] = {"agentId": agent_id, "payload": copy.deepcopy(payload)}
        self.durable_writes += 1

    def ack_pending_write_op(self, idempotency_key: str) -> None:
        self.pending_write_ops.pop(idempotency_key, None)

    def save_config(self, agent_id: str, kind: str, version: int, body: Any, etag: Optional[str] = None) -> None:
        self.config_cache[(agent_id, kind)] = {
            "version": version,
            "body": copy.deepcopy(body),
            "etag": etag,
        }
        self.durable_writes += 1

    def unsettled_for_agent(self, agent_id: str) -> List[Dict[str, Any]]:
        result = []
        for entry in self.ledger.values():
            if entry["agentId"] != agent_id:
                continue
            item: Dict[str, Any] = {
                "workId": entry["workId"],
                "claimKey": entry["claimKey"],
                "state": entry["state"],
            }
            if entry.get("outcome") is not None:
                item["outcome"] = entry["outcome"]
            result.append(item)
        return result


class StreamingWriter:
    """Reference NCP 2.0 streaming writer enforcing §8.1 commit cadence."""

    def __init__(
        self,
        agent_id: str,
        conversation_id: str,
        send_delta: Callable[[Dict[str, Any]], None],
        send_commit: Callable[[Dict[str, Any]], None],
        *,
        commit_interval_s: float = 1.0,
        commit_bytes: int = COMMIT_BYTES_THRESHOLD,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.agent_id = agent_id
        self.conversation_id = conversation_id
        self.message_id = make_uuid7()
        self._send_delta = send_delta
        self._send_commit = send_commit
        self.commit_interval_s = commit_interval_s
        self.commit_bytes = commit_bytes
        self._clock = clock

        self.full_text = ""
        self.offset = 0
        self.uncommitted_bytes = 0
        self.revision = 0
        self.last_commit_at = self._clock()
        self.commits: List[Dict[str, Any]] = []
        self.deltas: List[Dict[str, Any]] = []
        self.finalized = False

    def append(self, text: str) -> Optional[Dict[str, Any]]:
        if self.finalized:
            raise ValueError("Cannot append after final commit")
        delta = {
            "messageId": self.message_id,
            "conversationId": self.conversation_id,
            "offset": self.offset,
            "text": text,
        }
        self.deltas.append(delta)
        self._send_delta(delta)
        self.full_text += text
        self.offset += len(text)
        self.uncommitted_bytes += len(text.encode("utf-8"))
        now = self._clock()
        if self.uncommitted_bytes >= self.commit_bytes or (now - self.last_commit_at) >= self.commit_interval_s:
            return self._commit(final=False)
        return None

    def boundary(self) -> Optional[Dict[str, Any]]:
        """Trigger a non-final commit at a segment or tool boundary."""
        if self.finalized:
            return None
        return self._commit(final=False)

    def tick(self) -> Optional[Dict[str, Any]]:
        """Trigger a time-cadence commit if commit_interval_s has elapsed with uncommitted text."""
        if self.finalized or self.uncommitted_bytes == 0:
            return None
        if (self._clock() - self.last_commit_at) >= self.commit_interval_s:
            return self._commit(final=False)
        return None

    def finish(self, extra_body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        self.finalized = True
        return self._commit(final=True, extra_body=extra_body)

    def _commit(self, *, final: bool, extra_body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        self.revision += 1
        body: Dict[str, Any] = {"text": self.full_text}
        if extra_body:
            body.update(copy.deepcopy(extra_body))
        payload = {
            "messageId": self.message_id,
            "conversationId": self.conversation_id,
            "revision": self.revision,
            "final": final,
            "body": body,
        }
        self.uncommitted_bytes = 0
        self.last_commit_at = self._clock()
        self.commits.append(payload)
        self._send_commit(payload)
        return payload


class ReferenceHostClient:
    """Reference NCP 2.0 Host implementing session-scoped outbox, state dedup & HTTP/SSE."""

    def __init__(
        self,
        port: int,
        credential: str,
        host_id: str,
        store: Optional[DurableHostStore] = None,
        *,
        timeout: float = 5.0,
    ) -> None:
        self.port = port
        self.credential = credential
        self.host_id = host_id
        self.host_generation = str(uuid.uuid4())
        self.store = store if store is not None else DurableHostStore()
        self.timeout = timeout

        self.session_id: Optional[str] = None
        self.session_epoch: int = 0
        self.next_seq: int = 1
        self.last_down_seq: int = 0
        self.outbox: List[Dict[str, Any]] = []
        self.permanent_rejections: List[Dict[str, Any]] = []
        self.deferred_events: List[Dict[str, Any]] = []
        self.op_results: Dict[str, Dict[str, Any]] = {}
        self.settled_replies: List[Dict[str, Any]] = []
        self.last_state_sent: Dict[Tuple[str, str], Tuple[Any, int]] = {}
        self.current_state: Dict[Tuple[str, str], Any] = {}
        self.agents_config: List[Dict[str, Any]] = []

    def _raw_post(self, frames: List[Dict[str, Any]], session_id: Optional[str] = None) -> Tuple[int, Dict[str, Any], Dict[str, str]]:
        headers = {
            "Authorization": "Bearer " + self.credential,
            "Content-Type": "application/json",
        }
        if session_id is not None:
            headers["X-Nilo-Session"] = session_id
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=self.timeout)
        try:
            conn.request("POST", "/api/v2/machine/up", _wire_json({"frames": frames}), headers)
            resp = conn.getresponse()
            raw = resp.read(MAX_FRAME_BYTES + 1)
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, json.loads(raw.decode("utf-8")), resp_headers
        finally:
            conn.close()

    def raw_get(self, path: str, headers: Optional[Dict[str, str]] = None) -> Tuple[int, bytes, Dict[str, str]]:
        req_headers = {"Authorization": "Bearer " + self.credential}
        if headers:
            req_headers.update(headers)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=self.timeout)
        try:
            conn.request("GET", path, headers=req_headers)
            resp = conn.getresponse()
            body = resp.read(MAX_FRAME_BYTES * 2)
            return resp.status, body, {k.lower(): v for k, v in resp.getheaders()}
        finally:
            conn.close()

    def connect(
        self,
        agents: Sequence[Dict[str, Any]],
        *,
        emit_current_state: bool = True,
        rpc_methods: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        # §3.4: On new hello, discard every unacknowledged frame of the old session
        self.outbox.clear()
        self.agents_config = [copy.deepcopy(a) for a in agents]
        hello_agents = []
        for a in self.agents_config:
            aid = a["agentId"]
            merged_cfg = dict(a.get("config") or {})
            for (c_aid, kind), rec in self.store.config_cache.items():
                if c_aid == aid and kind not in merged_cfg:
                    merged_cfg[kind] = rec["version"]
            unsettled = list(a.get("unsettled") or [])
            if not unsettled:
                unsettled = self.store.unsettled_for_agent(aid)
            hello_agents.append({**a, "config": merged_cfg, "unsettled": unsettled})

        hello_payload: Dict[str, Any] = {
            "hostId": self.host_id,
            "hostKind": "core",
            "hostVersion": "2.0.0",
            "hostGeneration": self.host_generation,
            "agents": hello_agents,
        }
        if rpc_methods is not None:
            hello_payload["rpcMethods"] = list(rpc_methods)
        status, reply, _ = self._raw_post([make_frame("hello", 1, 0, hello_payload)], session_id=None)
        if status != 200 or reply.get("ack") != 1:
            raise RuntimeError(f"hello failed: status={status} reply={reply}")
        welcome_frame = reply["frames"][0]
        if welcome_frame["type"] != "welcome" or welcome_frame["seq"] != 1:
            raise RuntimeError(f"unexpected welcome: {welcome_frame}")
        welcome = welcome_frame["payload"]
        self.session_id = welcome["sessionId"]
        self.session_epoch = welcome["sessionEpoch"]
        self.next_seq = 2
        self.last_down_seq = 1

        # Re-queue durable pending commits and write ops under the new session (§3.4)
        for (_mid, _rev), rec in list(self.store.pending_commits.items()):
            self.enqueue_frame("message.commit", rec["payload"], agent_id=rec["agentId"], durable_commit=False)
        for _ikey, rec in list(self.store.pending_write_ops.items()):
            self.enqueue_frame("op.call", rec["payload"], agent_id=rec["agentId"], durable_write_op=False)

        # Re-emit current state once after welcome (§7)
        if emit_current_state and self.current_state:
            for (aid, key), val in list(self.current_state.items()):
                prev_rev = self.last_state_sent.get((aid, key), (None, 0))[1]
                rev = prev_rev + 1
                self.last_state_sent[(aid, key)] = (copy.deepcopy(val), rev)
                self.enqueue_frame("state.set", {"agentId": aid, "key": key, "value": copy.deepcopy(val), "rev": rev}, agent_id=aid)

        return welcome

    def enqueue_frame(
        self,
        kind: str,
        payload: Dict[str, Any],
        *,
        agent_id: Optional[str] = None,
        durable_commit: bool = False,
        durable_write_op: bool = False,
    ) -> Dict[str, Any]:
        if durable_commit and agent_id is not None:
            self.store.save_pending_commit(agent_id, payload)
        if durable_write_op and agent_id is not None:
            self.store.save_pending_write_op(agent_id, payload)
        f = make_frame(kind, self.next_seq, self.last_down_seq, copy.deepcopy(payload), agent_id=agent_id)
        self.next_seq += 1
        self.outbox.append(f)
        return f

    def publish_state(self, agent_id: str, key: str, value: Any) -> bool:
        """Send state.set ONLY when value changed (§7). Returns True if enqueued."""
        state_key = (agent_id, key)
        prev = self.last_state_sent.get(state_key)
        self.current_state[state_key] = copy.deepcopy(value)
        if prev is not None and _canonical_json(prev[0]) == _canonical_json(value):
            return False
        next_rev = (prev[1] + 1) if prev is not None else 1
        self.last_state_sent[state_key] = (copy.deepcopy(value), next_rev)
        self.enqueue_frame(
            "state.set",
            {"agentId": agent_id, "key": key, "value": copy.deepcopy(value), "rev": next_rev},
            agent_id=agent_id,
        )
        return True

    def clear_state(self, agent_id: str, key: str) -> None:
        self.current_state.pop((agent_id, key), None)
        self.last_state_sent.pop((agent_id, key), None)
        self.enqueue_frame("state.clear", {"agentId": agent_id, "key": key}, agent_id=agent_id)

    def flush_outbox(self, *, auto_reconnect_on_stale: bool = False) -> Tuple[int, List[Dict[str, Any]]]:
        """Flush outbox in seq order, handling applied, permanent rejection, deferral, and stale_session."""
        all_inline: List[Dict[str, Any]] = []
        while self.outbox:
            batch = list(self.outbox)
            status, reply, headers = self._raw_post(batch, session_id=self.session_id)
            if status == 409 and reply.get("error", {}).get("code") == "stale_session":
                # §3.4: Discard every unacknowledged frame of the dead session
                self.outbox.clear()
                if auto_reconnect_on_stale:
                    self.connect(self.agents_config, emit_current_state=False)
                    continue
                return status, all_inline
            if status == 429:
                retry_s = float(headers.get("retry-after", "0.05"))
                self.deferred_events.append({"http429": True, "retryAfterS": retry_s, "at": time.monotonic()})
                time.sleep(retry_s)
                continue
            if status != 200:
                raise RuntimeError(f"Unexpected upstream status {status}: {reply}")

            ack = int(reply["ack"])
            inline = reply.get("frames") or []
            all_inline.extend(inline)

            # Drop all frames <= ack (applied or permanently rejected)
            acked_frames = [f for f in self.outbox if f["seq"] <= ack]
            self.outbox = [f for f in self.outbox if f["seq"] > ack]

            # Record acked durable commits & write ops
            for af in acked_frames:
                if af["type"] == "message.commit":
                    self.store.ack_pending_commit(af["payload"]["messageId"], af["payload"]["revision"])
                elif af["type"] == "op.call" and "idempotencyKey" in af["payload"]:
                    self.store.ack_pending_write_op(af["payload"]["idempotencyKey"])

            deferred_ms: Optional[int] = None
            for rf in inline:
                if rf["type"] == "error":
                    code = rf["payload"].get("code")
                    if code in PERMANENT_ERROR_CODES:
                        self.permanent_rejections.append(rf["payload"])
                    elif code in DEFERRED_ERROR_CODES:
                        deferred_ms = int(rf["payload"].get("retryAfterMs", 50))
                        self.deferred_events.append({
                            "http429": False,
                            "code": code,
                            "refSeq": rf["payload"].get("refSeq"),
                            "retryAfterMs": deferred_ms,
                            "at": time.monotonic(),
                        })
                elif rf["type"] == "op.result":
                    self.op_results[rf["payload"]["callId"]] = rf["payload"]
                elif rf["type"] == "work.settled":
                    self.settled_replies.append(rf["payload"])
                    if rf["payload"].get("status") in ("ok", "duplicate", "fenced"):
                        self.store.remove_ledger(rf["payload"]["claimKey"])

            if deferred_ms is not None and self.outbox:
                time.sleep(deferred_ms / 1000.0)
                continue
            break
        return 200, all_inline

    def read_stream_frames(
        self,
        *,
        after: Optional[int] = None,
        count: int = 1,
        timeout: float = 2.0,
        want_types: Optional[Iterable[str]] = None,
    ) -> List[Dict[str, Any]]:
        cursor = self.last_down_seq if after is None else after
        want = set(want_types) if want_types is not None else None
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        collected: List[Dict[str, Any]] = []
        try:
            conn.request(
                "GET",
                "/api/v2/machine/stream",
                headers={
                    "Authorization": "Bearer " + self.credential,
                    "X-Nilo-Session": self.session_id or "",
                    "Last-Event-ID": str(cursor),
                    "Accept": "text/event-stream",
                },
            )
            resp = conn.getresponse()
            if resp.status != 200:
                raise RuntimeError(f"Stream rejected: status={resp.status}")
            deadline = time.monotonic() + timeout
            while len(collected) < count and time.monotonic() < deadline:
                try:
                    line = resp.readline(MAX_FRAME_BYTES + 1)
                except (socket.timeout, TimeoutError):
                    break
                if not line:
                    break
                if line.startswith(b"data:"):
                    f = json.loads(line[5:].decode("utf-8"))
                    if f.get("seq", 0) > self.last_down_seq:
                        self.last_down_seq = f["seq"]
                    if want is None or f["type"] in want:
                        collected.append(f)
        finally:
            conn.close()
        return collected


# ---------------------------------------------------------------------------
# Local Transport (NCP2.md §10): Core Unix Socket Server + In-Memory Connector
# ---------------------------------------------------------------------------


class LocalTransportCore:
    """Reference Core bridging multiple connectors over Unix socket NDJSON to one Hub Stream."""

    def __init__(
        self,
        hub_port: int,
        credential: str,
        host_id: str,
        socket_path: str,
        secret: str,
        store: Optional[DurableHostStore] = None,
        *,
        timeout: float = 5.0,
    ) -> None:
        self.host = ReferenceHostClient(hub_port, credential, host_id, store=store, timeout=timeout)
        self.socket_path = socket_path
        self.secret = secret
        self.timeout = timeout

        self.lock = threading.RLock()
        self.closed = threading.Event()
        self._listen_sock: Optional[socket.socket] = None
        self._accept_thread: Optional[threading.Thread] = None
        self._stream_thread: Optional[threading.Thread] = None
        self._client_threads: List[threading.Thread] = []

        # agentId -> {conn, down_seq, last_up_seq, declaration, instance_id}
        self.connectors: Dict[str, Dict[str, Any]] = {}
        self.events: List[Tuple[float, str, Any]] = []
        self.hub_receipts_sent: List[str] = []
        self.last_attach_reconciles: Dict[str, List[Dict[str, Any]]] = {}

        # Fault-injection hook for §11.11: drop local socket BEFORE ledger write & ack on work.start
        self.drop_before_work_start_ack: set = set()  # set of workIds

    def _record_event(self, kind: str, detail: Any) -> None:
        with self.lock:
            self.events.append((time.monotonic(), kind, detail))

    def start(self, initial_agents: Optional[Sequence[Dict[str, Any]]] = None) -> Dict[str, Any]:
        welcome = self.host.connect(initial_agents or [], emit_current_state=False)
        self._listen_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if os.path.exists(self.socket_path):
            os.unlink(self.socket_path)
        self._listen_sock.bind(self.socket_path)
        os.chmod(self.socket_path, 0o600)
        self._listen_sock.listen(16)
        self._listen_sock.settimeout(0.1)

        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._accept_thread.start()
        self._stream_thread = threading.Thread(target=self._hub_stream_loop, daemon=True)
        self._stream_thread.start()
        return welcome

    def close(self) -> None:
        self.closed.set()
        if self._listen_sock is not None:
            try:
                self._listen_sock.close()
            except OSError:
                pass
        with self.lock:
            for info in list(self.connectors.values()):
                try:
                    info["conn"].close()
                except OSError:
                    pass
            self.connectors.clear()
        if self._accept_thread is not None:
            self._accept_thread.join(timeout=2.0)
        if self._stream_thread is not None:
            self._stream_thread.join(timeout=2.0)
        for t in self._client_threads:
            t.join(timeout=1.0)
        if os.path.exists(self.socket_path):
            try:
                os.unlink(self.socket_path)
            except OSError:
                pass

    def _send_local_line(self, conn: socket.socket, frame_obj: Dict[str, Any]) -> None:
        data = (json.dumps(frame_obj) + "\n").encode("utf-8")
        conn.sendall(data)

    def _accept_loop(self) -> None:
        assert self._listen_sock is not None
        while not self.closed.is_set():
            try:
                conn, _ = self._listen_sock.accept()
            except (socket.timeout, TimeoutError):
                continue
            except OSError:
                break
            t = threading.Thread(target=self._handle_connector, args=(conn,), daemon=True)
            t.start()
            self._client_threads.append(t)

    def _handle_connector(self, conn: socket.socket) -> None:
        conn.settimeout(0.2)
        buf = b""
        agent_id: Optional[str] = None
        try:
            # First line MUST be hello with hostKind="connector" and valid secret
            deadline = time.monotonic() + self.timeout
            hello_line = None
            while not self.closed.is_set() and time.monotonic() < deadline:
                if b"\n" in buf:
                    hello_line, buf = buf.split(b"\n", 1)
                    break
                try:
                    chunk = conn.recv(65536)
                except (socket.timeout, TimeoutError):
                    continue
                if not chunk:
                    return
                buf += chunk
            if hello_line is None:
                return
            hello_frame = json.loads(hello_line.decode("utf-8"))
            payload = hello_frame.get("payload") or {}
            provided_secret = payload.get("secret")
            if (
                hello_frame.get("type") != "hello"
                or payload.get("hostKind") != "connector"
                or not isinstance(provided_secret, str)
                or not hmac.compare_digest(provided_secret, self.secret)
            ):
                self._send_local_line(
                    conn,
                    make_frame("error", 1, 0, {"code": "unauthorized", "message": "invalid core secret"}),
                )
                return

            agents = payload.get("agents") or []
            if len(agents) != 1:
                self._send_local_line(
                    conn,
                    make_frame("error", 1, 0, {"code": "bad_frame", "message": "connector hello requires one agent"}),
                )
                return

            agent_desc = copy.deepcopy(agents[0])
            agent_id = agent_desc["agentId"]
            # Attach agent to Core's EXISTING Hub Stream with Core's durable unsettled entries (§4.4)
            with self.lock:
                agent_desc["unsettled"] = self.host.store.unsettled_for_agent(agent_id)
                self.host.enqueue_frame("agent.attach", agent_desc, agent_id=agent_id)
                _, replies = self.host.flush_outbox()
            attached = [r["payload"] for r in replies if r["type"] == "agent.attached" and r["payload"].get("agentId") == agent_id]
            if not attached or not attached[0].get("accepted"):
                code = attached[0].get("code", "approval_mismatch") if attached else "agent_unavailable"
                self._send_local_line(
                    conn,
                    make_frame(
                        "welcome",
                        1,
                        1,
                        {
                            "sessionId": self.host.session_id,
                            "sessionEpoch": self.host.session_epoch,
                            "maxFrameBytes": MAX_FRAME_BYTES,
                            "agents": [{"agentId": agent_id, "accepted": False, "code": code}],
                            "reconcile": [],
                        },
                    ),
                )
                return

            reconcile = attached[0].get("reconcile") or []
            with self.lock:
                self.last_attach_reconciles[agent_id] = copy.deepcopy(reconcile)
                info = {
                    "conn": conn,
                    "down_seq": 1,
                    "last_up_seq": 1,
                    "agent_id": agent_id,
                }
                self.connectors[agent_id] = info
                self._send_local_line(
                    conn,
                    make_frame(
                        "welcome",
                        1,
                        1,
                        {
                            "sessionId": self.host.session_id,
                            "sessionEpoch": self.host.session_epoch,
                            "maxFrameBytes": MAX_FRAME_BYTES,
                            "agents": [{"agentId": agent_id, "accepted": True}],
                            "reconcile": reconcile,
                        },
                    ),
                )
                # Push cached configs without contacting Hub (§10)
                for (c_aid, kind), doc in self.host.store.config_cache.items():
                    if c_aid == agent_id:
                        info["down_seq"] += 1
                        self._send_local_line(
                            conn,
                            make_frame(
                                "config.set",
                                info["down_seq"],
                                info["last_up_seq"],
                                {"agentId": agent_id, "kind": kind, "version": doc["version"], "body": doc["body"]},
                                agent_id=agent_id,
                            ),
                        )

            # Frame read loop from connector
            while not self.closed.is_set():
                while b"\n" in buf:
                    raw_line, buf = buf.split(b"\n", 1)
                    if not raw_line.strip():
                        continue
                    cframe = json.loads(raw_line.decode("utf-8"))
                    if not self._handle_connector_frame(agent_id, cframe):
                        return
                try:
                    chunk = conn.recv(65536)
                except (socket.timeout, TimeoutError):
                    continue
                if not chunk:
                    return
                buf += chunk
        except (OSError, json.JSONDecodeError):
            return
        finally:
            if agent_id is not None:
                with self.lock:
                    cur = self.connectors.get(agent_id)
                    if cur is not None and cur["conn"] is conn:
                        del self.connectors[agent_id]
            try:
                conn.close()
            except OSError:
                pass

    def _send_connector_ack_locked(self, agent_id: str) -> None:
        info = self.connectors.get(agent_id)
        if info is None:
            return
        info["down_seq"] += 1
        ack_frame = make_frame("ack", info["down_seq"], info["last_up_seq"], {}, agent_id=agent_id)
        # Record before sending: the peer may observe the ack and log its upstream
        # call before this thread resumes, which would invert the timestamps.
        self._record_event("core_sent_ack", {"agentId": agent_id, "ack": info["last_up_seq"]})
        self._send_local_line(info["conn"], ack_frame)

    def _handle_connector_frame(self, agent_id: str, cframe: Dict[str, Any]) -> bool:
        ftype = cframe.get("type")
        seq = int(cframe.get("seq", 0))
        payload = cframe.get("payload") or {}

        with self.lock:
            info = self.connectors.get(agent_id)
            if info is None:
                return False

            if ftype == "work.receipt":
                ckey = payload["claimKey"]
                wid = payload["workId"]
                # Persist to Core's durable ledger BEFORE acking connector and forwarding to Hub (§10)
                if ckey not in self.host.store.ledger:
                    self.host.store.record_ledger(
                        ckey,
                        {
                            "workId": wid,
                            "claimKey": ckey,
                            "agentId": agent_id,
                            "digest": payload.get("digest"),
                            "state": "received",
                            "outcome": None,
                        },
                    )
                info["last_up_seq"] = seq
                self._send_connector_ack_locked(agent_id)
                self.hub_receipts_sent.append(wid)
                self.host.enqueue_frame("work.receipt", payload, agent_id=agent_id)
                self.host.flush_outbox()
                return True

            if ftype == "work.start":
                wid = payload["workId"]
                ckey = payload["claimKey"]
                if wid in self.drop_before_work_start_ack:
                    # §11.11 fault injection: drop local socket BEFORE recording running & BEFORE ack
                    self.drop_before_work_start_ack.discard(wid)
                    self._record_event("core_dropped_before_start_ack", {"workId": wid})
                    return False
                # §10: Core MUST record running in durable ledger BEFORE sending ack
                entry = self.host.store.ledger.get(ckey)
                if entry is not None:
                    entry = copy.deepcopy(entry)
                    entry["state"] = "running"
                    self.host.store.record_ledger(ckey, entry)
                    self._record_event("core_ledger_wrote_running", {"workId": wid, "seq": seq})
                info["last_up_seq"] = seq
                self._send_connector_ack_locked(agent_id)
                self.host.enqueue_frame("work.start", payload, agent_id=agent_id)
                self.host.flush_outbox()
                return True

            if ftype == "work.settle":
                ckey = payload["claimKey"]
                entry = self.host.store.ledger.get(ckey)
                if entry is not None:
                    entry = copy.deepcopy(entry)
                    entry["state"] = "done"
                    entry["outcome"] = payload.get("outcome")
                    self.host.store.record_ledger(ckey, entry)
                info["last_up_seq"] = seq
                self._send_connector_ack_locked(agent_id)
                self.host.enqueue_frame("work.settle", payload, agent_id=agent_id)
                _, replies = self.host.flush_outbox()
                for rf in replies:
                    if rf["type"] == "work.settled" and rf.get("agentId") == agent_id:
                        info["down_seq"] += 1
                        self._send_local_line(
                            info["conn"],
                            make_frame("work.settled", info["down_seq"], info["last_up_seq"], rf["payload"], agent_id=agent_id),
                        )
                return True

            if ftype == "state.set":
                # §10: Core deduplicates state.set against last value before sending upstream
                info["last_up_seq"] = seq
                self._send_connector_ack_locked(agent_id)
                if self.host.publish_state(agent_id, payload["key"], payload["value"]):
                    self.host.flush_outbox()
                return True

            info["last_up_seq"] = seq
            self._send_connector_ack_locked(agent_id)
            return True

    def _hub_stream_loop(self) -> None:
        while not self.closed.is_set():
            conn = http.client.HTTPConnection("127.0.0.1", self.host.port, timeout=0.3)
            try:
                with self.lock:
                    sid = self.host.session_id
                    cursor = self.host.last_down_seq
                conn.request(
                    "GET",
                    "/api/v2/machine/stream",
                    headers={
                        "Authorization": "Bearer " + self.host.credential,
                        "X-Nilo-Session": sid or "",
                        "Last-Event-ID": str(cursor),
                        "Accept": "text/event-stream",
                    },
                )
                resp = conn.getresponse()
                if resp.status != 200:
                    time.sleep(0.05)
                    continue
                while not self.closed.is_set():
                    try:
                        line = resp.readline(MAX_FRAME_BYTES + 1)
                    except (socket.timeout, TimeoutError):
                        continue
                    if not line:
                        break
                    if not line.startswith(b"data:"):
                        continue
                    f = json.loads(line[5:].decode("utf-8"))
                    with self.lock:
                        if f.get("seq", 0) > self.host.last_down_seq:
                            self.host.last_down_seq = f["seq"]
                        aid = f.get("agentId")
                        if f["type"] == "config.set" and aid is not None:
                            doc = f["payload"]
                            self.host.store.save_config(aid, doc["kind"], doc["version"], doc["body"])
                        info = self.connectors.get(aid) if aid else None
                        if info is not None:
                            info["down_seq"] += 1
                            fwd = make_frame(f["type"], info["down_seq"], info["last_up_seq"], f["payload"], agent_id=aid)
                            try:
                                self._send_local_line(info["conn"], fwd)
                            except OSError:
                                pass
            except OSError:
                time.sleep(0.02)
            finally:
                conn.close()


class LocalConnectorClient:
    """In-memory NCP 2.0 Connector speaking Local Transport NDJSON to Core (§10)."""

    def __init__(self, socket_path: str, secret: str, agent_desc: Dict[str, Any], *, timeout: float = 3.0) -> None:
        self.socket_path = socket_path
        self.secret = secret
        self.agent_desc = copy.deepcopy(agent_desc)
        self.agent_id = agent_desc["agentId"]
        self.timeout = timeout

        self._sock: Optional[socket.socket] = None
        self._buf = b""
        self.next_seq = 1
        self.last_down_seq = 0
        self.last_core_ack = 0
        self.welcome: Optional[Dict[str, Any]] = None
        self.events: List[Tuple[float, str, Any]] = []
        self.received_frames: List[Dict[str, Any]] = []

    def connect(self) -> Dict[str, Any]:
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.settimeout(self.timeout)
        self._sock.connect(self.socket_path)
        hello = make_frame(
            "hello",
            self.next_seq,
            0,
            {
                "hostId": "connector-" + self.agent_id,
                "hostKind": "connector",
                "hostVersion": "2.0.0",
                "hostGeneration": str(uuid.uuid4()),
                "secret": self.secret,
                "agents": [self.agent_desc],
            },
        )
        self.next_seq += 1
        self._send(hello)
        first = self.read_frame(timeout=self.timeout)
        if first is None:
            raise ConnectionError("Core closed connection before welcome")
        if first["type"] == "error":
            raise PermissionError(f"Core rejected connector: {first['payload']}")
        if first["type"] != "welcome":
            raise RuntimeError(f"Unexpected local frame: {first}")
        self.welcome = first["payload"]
        return first["payload"]

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _send(self, frame_obj: Dict[str, Any]) -> None:
        assert self._sock is not None
        self._sock.sendall((json.dumps(frame_obj) + "\n").encode("utf-8"))

    def read_frame(self, timeout: Optional[float] = None) -> Optional[Dict[str, Any]]:
        assert self._sock is not None
        self._sock.settimeout(timeout if timeout is not None else self.timeout)
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
        while time.monotonic() < deadline:
            if b"\n" in self._buf:
                line, self._buf = self._buf.split(b"\n", 1)
                if not line.strip():
                    continue
                f = json.loads(line.decode("utf-8"))
                self.last_down_seq = max(self.last_down_seq, int(f.get("seq", 0)))
                self.last_core_ack = max(self.last_core_ack, int(f.get("ack", 0)))
                self.received_frames.append(f)
                if f.get("ack", 0) > 0:
                    self.events.append((time.monotonic(), "connector_received_ack", {"ack": f["ack"], "type": f["type"]}))
                return f
            try:
                chunk = self._sock.recv(65536)
            except (socket.timeout, TimeoutError):
                return None
            if not chunk:
                return None
            self._buf += chunk
        return None

    def wait_for_frame(self, kind: str, timeout: float = 3.0) -> Dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            f = self.read_frame(timeout=max(0.05, deadline - time.monotonic()))
            if f is None:
                raise ConnectionError(f"Connection closed or timed out waiting for {kind}")
            if f["type"] == kind:
                return f
        raise TimeoutError(f"Timed out waiting for {kind}")

    def send_and_wait_ack(self, kind: str, payload: Dict[str, Any], timeout: float = 2.0) -> Tuple[int, float]:
        seq = self.next_seq
        self.next_seq += 1
        sent_at = time.monotonic()
        self._send(make_frame(kind, seq, self.last_down_seq, payload, agent_id=self.agent_id))
        deadline = sent_at + timeout
        while self.last_core_ack < seq:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Timed out waiting for Core durable ack for {kind} seq={seq}")
            f = self.read_frame(timeout=remaining)
            if f is None:
                raise ConnectionError(f"Local connection dropped before Core ack for {kind} seq={seq}")
        return seq, time.monotonic() - sent_at

    def execute_after_start_ack(
        self,
        work_id: str,
        claim_key: str,
        upstream_fn: Callable[[], Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        """Send work.start, wait for Core's durable ack, and ONLY THEN call upstream (§10)."""
        try:
            _, ack_latency = self.send_and_wait_ack("work.start", {"workId": work_id, "claimKey": claim_key})
        except (ConnectionError, OSError):
            # Connection dropped before Core acknowledged work.start -> MUST NOT call upstream!
            return None
        self.events.append((time.monotonic(), "connector_called_upstream", {"workId": work_id, "ackLatencyS": ack_latency}))
        result = upstream_fn()
        self.send_and_wait_ack(
            "work.settle",
            {"workId": work_id, "claimKey": claim_key, "outcome": "completed", "result": result},
        )
        return result


# ---------------------------------------------------------------------------
# All Twelve Section 11 Offline Fixture Scenarios
# ---------------------------------------------------------------------------


def _run_scenario_1_handshake(idle_seconds: float, timeout: float) -> ScenarioResult:
    hub = ReferenceHub()
    hub.start()
    try:
        cred_a = hub.register_host()
        cred_b = hub.register_host()
        good_agent = hub.register_agent(cred_a)
        bad_decl_agent = hub.register_agent(cred_a)
        bad_decl_agent_wrong = copy.deepcopy(bad_decl_agent)
        bad_decl_agent_wrong["declaration"]["version"] = "9.9.9-unapproved"
        other_agent = hub.register_agent(cred_b)

        host_a1 = ReferenceHostClient(hub.port, cred_a, "shared-local-host-id", timeout=timeout)
        host_b = ReferenceHostClient(hub.port, cred_b, "shared-local-host-id", timeout=timeout)

        # 1. hello / welcome + per-agent approval_mismatch isolation
        w1 = host_a1.connect([good_agent, bad_decl_agent_wrong])
        agent_map = {a["agentId"]: a for a in w1["agents"]}
        assert agent_map[good_agent["agentId"]]["accepted"] is True
        assert agent_map[bad_decl_agent["agentId"]]["accepted"] is False
        assert agent_map[bad_decl_agent["agentId"]]["code"] == "approval_mismatch"

        # 2. Different credential with identical hostId does NOT take over host A
        wb = host_b.connect([other_agent])
        assert wb["sessionId"] != w1["sessionId"]
        st_a_still_live, rep_a, _ = host_a1._raw_post([], session_id=w1["sessionId"])
        assert st_a_still_live == 200 and rep_a["ack"] == 1

        # 3. Epoch takeover on same credential (even with different hostId)
        host_a2 = ReferenceHostClient(hub.port, cred_a, "different-host-id", timeout=timeout)
        w2 = host_a2.connect([good_agent])
        assert w2["sessionId"] != w1["sessionId"]
        assert w2["sessionEpoch"] > w1["sessionEpoch"]

        # 4. Old session rejected with 409 stale_session on empty POST, non-empty POST, and stream GET
        for frames in ([], [make_frame("conformance.unknown", 2, 1, {})]):
            st, rep, _ = host_a1._raw_post(frames, session_id=w1["sessionId"])
            assert st == 409 and rep["error"]["code"] == "stale_session", (st, rep)
        st_get, raw_get, _ = host_a1.raw_get("/api/v2/machine/stream", headers={"X-Nilo-Session": w1["sessionId"]})
        assert st_get == 409 and json.loads(raw_get)["error"]["code"] == "stale_session"

        return ScenarioResult(
            id=1, slug="handshake", title="Handshake", status="PASS", mode="fixture",
            detail="hello/welcome, per-agent declaration approval, credential-only host fencing, epoch takeover, and 409 stale_session on POST/GET verified",
            checks=[
                "hello/welcome inline",
                "per-agent approval_mismatch isolation",
                "credential-based host identity (not hostId)",
                "epoch takeover increments sessionEpoch",
                "stale_session 409 on empty POST, non-empty POST, and SSE GET",
            ],
        )
    finally:
        hub.close()


def _run_scenario_2_idle(idle_seconds: float, timeout: float) -> ScenarioResult:
    # For fast offline fixture (< 60s), scale keepalive intervals proportionally;
    # for full 5-minute runs (>= 60s), use the exact 20s SSE / 30s upstream spec intervals.
    if idle_seconds >= 60.0:
        sse_interval = 20.0
        keepalive_interval = 30.0
        min_comments = max(1, int(idle_seconds // 20) - 1)
        min_keepalives = max(1, int(idle_seconds // 30) - 1)
    else:
        sse_interval = max(0.015, idle_seconds / 12.0)
        keepalive_interval = max(0.015, idle_seconds / 10.0)
        min_comments = 2
        min_keepalives = 2

    hub = ReferenceHub(sse_comment_interval=sse_interval)
    hub.start()
    try:
        cred = hub.register_host()
        agent = hub.register_agent(cred)
        # Report current declaration version so no config catch-up frames fire during idle
        agent["config"] = {"declaration": 1}
        host = ReferenceHostClient(hub.port, cred, "idle-fixture-host", timeout=max(timeout, 45.0))
        welcome = host.connect([agent], emit_current_state=False)
        session_id = welcome["sessionId"]

        durable_hub_before = hub.durable_writes
        durable_host_before = host.store.durable_writes

        stopped = threading.Event()
        keepalive_count = 0
        failures: List[Exception] = []

        def keepalive_loop() -> None:
            nonlocal keepalive_count
            while not stopped.wait(keepalive_interval):
                try:
                    st, rep, _ = host._raw_post([], session_id=session_id)
                    if st != 200 or rep["ack"] != 1 or rep["frames"]:
                        raise AssertionError(f"unexpected idle keepalive reply: {st} {rep}")
                    keepalive_count += 1
                except Exception as exc:
                    failures.append(exc)
                    return

        t = threading.Thread(target=keepalive_loop, daemon=True)
        t.start()
        comments = 0
        conn = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=max(5.0, sse_interval * 4))
        try:
            conn.request(
                "GET",
                "/api/v2/machine/stream",
                headers={
                    "Authorization": "Bearer " + cred,
                    "X-Nilo-Session": session_id,
                    "Last-Event-ID": "1",
                    "Accept": "text/event-stream",
                },
            )
            resp = conn.getresponse()
            assert resp.status == 200
            start = time.monotonic()
            max_wait = idle_seconds if idle_seconds >= 60.0 else max(idle_seconds, 2.0)
            while True:
                elapsed = time.monotonic() - start
                if elapsed >= idle_seconds and (idle_seconds >= 60.0 or (comments >= min_comments and keepalive_count >= min_keepalives) or elapsed >= max_wait):
                    break
                line = resp.readline(8193)
                assert line, "idle stream closed unexpectedly"
                if line.strip():
                    assert line.startswith(b":"), f"non-keepalive traffic on idle stream: {line!r}"
                    comments += 1
                if failures:
                    raise failures[0]
        finally:
            stopped.set()
            conn.close()
            t.join(timeout=2.0)

        if failures:
            raise failures[0]
        assert comments >= min_comments, f"expected >= {min_comments} SSE comments, got {comments}"
        assert keepalive_count >= min_keepalives, f"expected >= {min_keepalives} keepalives, got {keepalive_count}"
        assert hub.durable_writes == durable_hub_before, f"Hub durable writes during idle: {hub.durable_log}"
        assert host.store.durable_writes == durable_host_before, "Host durable writes during idle"
        assert len(hub.received_upstream_frames[session_id]) == 1, "Only hello frame may be sent; idle uses empty keepalives"

        return ScenarioResult(
            id=2, slug="idle", title="Idle", status="PASS", mode="fixture",
            detail=f"{idle_seconds:.2f}s idle window ({comments} SSE comments, {keepalive_count} empty keepalives, 0 Hub durable writes, 0 Host durable writes)",
            checks=[
                f"idle_seconds={idle_seconds:.2f}s",
                f"sse_comments={comments}",
                f"empty_keepalives={keepalive_count}",
                "zero Hub durable records",
                "zero Host durable records",
            ],
        )
    finally:
        hub.close()


def _run_scenario_3_delivery(idle_seconds: float, timeout: float) -> ScenarioResult:
    hub = ReferenceHub()
    hub.start()
    try:
        cred = hub.register_host()
        agent = hub.register_agent(cred)
        agent["config"] = {"declaration": 1}
        host = ReferenceHostClient(hub.port, cred, "delivery-host", timeout=timeout)
        welcome = host.connect([agent], emit_current_state=False)

        item1 = hub.enqueue_work(agent["agentId"], data={"text": "hello world"})
        offers = host.read_stream_frames(count=1, timeout=timeout, want_types={"work.offer"})
        assert len(offers) == 1
        offer = offers[0]
        work = offer["payload"]
        assert work["workId"] == item1["workId"]
        assert work["permitEpoch"] == welcome["sessionEpoch"]

        # Simulate duplicate offer handling via host durable ledger (§5.5)
        upstream_executions = 0
        identity = {"workId": work["workId"], "claimKey": work["claimKey"]}

        def handle_offer(off: Dict[str, Any]) -> None:
            nonlocal upstream_executions
            w = off["payload"]
            ckey = w["claimKey"]
            existing = host.store.ledger.get(ckey)
            if existing is None:
                host.store.record_ledger(ckey, {
                    "workId": w["workId"], "claimKey": ckey, "agentId": agent["agentId"],
                    "digest": w["digest"], "state": "received", "outcome": None,
                })
                host.enqueue_frame("work.receipt", {**identity, "digest": w["digest"], "outcome": "received"}, agent_id=agent["agentId"])
                host.flush_outbox()
                # Start + execute once
                host.store.record_ledger(ckey, {**host.store.ledger[ckey], "state": "running"})
                host.enqueue_frame("work.start", identity, agent_id=agent["agentId"])
                host.flush_outbox()
                upstream_executions += 1
            elif existing["state"] in ("received", "running"):
                # Duplicate offer while in-flight: re-receipt, NEVER re-execute
                host.enqueue_frame("work.receipt", {**identity, "digest": w["digest"], "outcome": "received"}, agent_id=agent["agentId"])
                host.flush_outbox()
            elif existing["state"] == "done":
                host.enqueue_frame("work.settle", existing["settle_payload"], agent_id=agent["agentId"])
                host.flush_outbox()

        handle_offer(offer)
        # Re-read the same unacknowledged SSE offer (duplicate offer while running)
        dup_offers = host.read_stream_frames(after=1, count=1, timeout=timeout, want_types={"work.offer"})
        assert dup_offers[0] == offer
        handle_offer(dup_offers[0])
        assert upstream_executions == 1, "Duplicate offer must not trigger a second execution"

        # Settle ok
        settle_payload_1 = {
            **identity,
            "outcome": "completed",
            "resultDigest": "sha256:first-digest",
            "result": {"b": 2, "a": "a<&>"},
        }
        host.store.record_ledger(work["claimKey"], {
            **host.store.ledger[work["claimKey"]],
            "state": "done", "outcome": "completed", "settle_payload": settle_payload_1,
        })
        host.enqueue_frame("work.settle", settle_payload_1, agent_id=agent["agentId"])
        _, replies1 = host.flush_outbox()
        settled1 = [r["payload"] for r in replies1 if r["type"] == "work.settled"]
        assert len(settled1) == 1 and settled1[0]["status"] == "ok"
        assert work["claimKey"] not in host.store.ledger

        # Duplicate settle: same content (reordered keys, different/omitted resultDigest) -> duplicate (§5.3)
        settle_payload_dup = {
            **identity,
            "outcome": "completed",
            "result": {"a": "a<&>", "b": 2},
        }
        host.enqueue_frame("work.settle", settle_payload_dup, agent_id=agent["agentId"])
        _, replies2 = host.flush_outbox()
        settled2 = [r["payload"] for r in replies2 if r["type"] == "work.settled"]
        assert len(settled2) == 1 and settled2[0]["status"] == "duplicate"

        # Content-based conflict check: different content with SAME resultDigest -> conflict & quarantined unknown
        item2 = hub.enqueue_work(agent["agentId"], data={"text": "conflict check"})
        offer2 = host.read_stream_frames(count=1, timeout=timeout, want_types={"work.offer"})[0]
        id2 = {"workId": offer2["payload"]["workId"], "claimKey": offer2["payload"]["claimKey"]}
        host.enqueue_frame("work.receipt", {**id2, "digest": offer2["payload"]["digest"], "outcome": "received"}, agent_id=agent["agentId"])
        host.enqueue_frame("work.settle", {**id2, "outcome": "completed", "resultDigest": "sha256:same", "result": {"v": 1}}, agent_id=agent["agentId"])
        _, rep_ok = host.flush_outbox()
        assert [r["payload"]["status"] for r in rep_ok if r["type"] == "work.settled"] == ["ok"]
        host.enqueue_frame("work.settle", {**id2, "outcome": "completed", "resultDigest": "sha256:same", "result": {"v": 2}}, agent_id=agent["agentId"])
        _, rep_conflict = host.flush_outbox()
        assert [r["payload"]["status"] for r in rep_conflict if r["type"] == "work.settled"] == ["conflict"]
        assert hub.works[item2["workId"]]["state"] == "unknown"

        # Control workKinds negotiation: undeclared control work MUST NOT be offered
        # even when control credit > 0; once declared on reconnect, Hub echoes and offers it.
        ctrl_item = hub.enqueue_work(
            agent["agentId"],
            kind="coding.action",
            channel="control",
            data={"id": str(uuid.uuid4()), "kind": "interrupt"},
        )
        undeclared_offers = host.read_stream_frames(count=1, timeout=0.15, want_types={"work.offer"})
        assert undeclared_offers == [], f"Undeclared control workKind must not be offered: {undeclared_offers}"

        declared_agent = {**agent, "workKinds": ["coding.action", "approval.resolve"]}
        welcome_ctrl = host.connect([declared_agent], emit_current_state=False)
        ctrl_admit = [a for a in welcome_ctrl["agents"] if a["agentId"] == agent["agentId"]][0]
        assert ctrl_admit.get("workKinds") == ["coding.action", "approval.resolve"]
        ctrl_offers = host.read_stream_frames(count=1, timeout=timeout, want_types={"work.offer"})
        assert len(ctrl_offers) == 1 and ctrl_offers[0]["payload"]["workId"] == ctrl_item["workId"]
        assert ctrl_offers[0]["payload"]["kind"] == "coding.action"
        ctrl_id = {"workId": ctrl_offers[0]["payload"]["workId"], "claimKey": ctrl_offers[0]["payload"]["claimKey"]}
        host.enqueue_frame("work.receipt", {**ctrl_id, "digest": ctrl_offers[0]["payload"]["digest"], "outcome": "received"}, agent_id=agent["agentId"])
        host.enqueue_frame("work.start", ctrl_id, agent_id=agent["agentId"])
        host.enqueue_frame("work.settle", {**ctrl_id, "outcome": "completed", "result": {"ok": True}}, agent_id=agent["agentId"])
        _, ctrl_rep = host.flush_outbox()
        assert [r["payload"]["status"] for r in ctrl_rep if r["type"] == "work.settled"] == ["ok"]

        return ScenarioResult(
            id=3, slug="delivery", title="Delivery", status="PASS", mode="fixture",
            detail="offer, receipt, start, duplicate offer suppression, settle ok, content-based duplicate settle, conflict quarantine, and workKinds gating verified",
            checks=[
                "offer/receipt/start/settle lifecycle",
                "duplicate offer re-receipted without second execution",
                "duplicate settle (reordered JSON, omitted digest) -> duplicate",
                "conflicting settle (same digest, different content) -> conflict + unknown",
                "undeclared control workKinds not offered despite positive control credit; declared kinds echoed and dispatched",
            ],
        )
    finally:
        hub.close()


def _run_scenario_4_lost_frames(idle_seconds: float, timeout: float) -> ScenarioResult:
    hub = ReferenceHub(default_offer_ttl=0.15)
    hub.start()
    try:
        cred = hub.register_host()
        agent = hub.register_agent(cred)
        agent["config"] = {"declaration": 1}
        host = ReferenceHostClient(hub.port, cred, "lost-frames-host", timeout=timeout)
        host.connect([agent], emit_current_state=False)

        # Part A: Lost work.settled -> resend exact settle -> duplicate
        item_a = hub.enqueue_work(agent["agentId"], data={"text": "lost settled"}, offer_ttl=5.0)
        offer_a = host.read_stream_frames(count=1, timeout=timeout, want_types={"work.offer"})[0]
        wa = offer_a["payload"]
        id_a = {"workId": wa["workId"], "claimKey": wa["claimKey"]}
        host.store.record_ledger(wa["claimKey"], {**id_a, "agentId": agent["agentId"], "state": "running"})
        host.enqueue_frame("work.receipt", {**id_a, "digest": wa["digest"], "outcome": "received"}, agent_id=agent["agentId"])
        host.enqueue_frame("work.start", id_a, agent_id=agent["agentId"])
        host.flush_outbox()

        settle_a = {**id_a, "outcome": "completed", "result": {"reply": "done-once"}}
        hub.drop_next_settle_response = True
        host.enqueue_frame("work.settle", settle_a, agent_id=agent["agentId"])
        dropped_seen = False
        try:
            host.flush_outbox()
        except (http.client.HTTPException, OSError):
            dropped_seen = True
        assert dropped_seen, "Expected simulated lost work.settled response"
        # Ledger still holds item A because work.settled was lost; resend with new seq
        assert wa["claimKey"] in host.store.ledger
        host.outbox.clear()
        host.enqueue_frame("work.settle", settle_a, agent_id=agent["agentId"])
        _, replies_a = host.flush_outbox()
        settled_a = [r["payload"] for r in replies_a if r["type"] == "work.settled"]
        assert len(settled_a) == 1 and settled_a[0]["status"] == "duplicate"
        assert wa["claimKey"] not in host.store.ledger

        # Part B: Lost receipt -> offer expires -> re-offer with SAME claimKey, workId, digest, data
        item_b = hub.enqueue_work(agent["agentId"], data={"text": "lost receipt"}, offer_ttl=0.15)
        first_offer = host.read_stream_frames(count=1, timeout=timeout, want_types={"work.offer"})[0]
        orig = first_offer["payload"]
        assert orig["workId"] == item_b["workId"]
        # Reconnect SSE before receipting -> replays exact same offer
        replayed = host.read_stream_frames(after=first_offer["seq"] - 1, count=1, timeout=timeout, want_types={"work.offer"})[0]
        assert replayed == first_offer
        # Wait past offerDeadline without sending work.receipt
        time.sleep(0.25)
        reoffer = host.read_stream_frames(after=first_offer["seq"], count=1, timeout=timeout, want_types={"work.offer"})[0]
        assert reoffer["seq"] > first_offer["seq"]
        for key in ("claimKey", "workId", "digest", "data"):
            assert reoffer["payload"][key] == orig[key], f"re-offer changed {key}"
        # Now receipt and settle cleanly
        id_b = {"workId": orig["workId"], "claimKey": orig["claimKey"]}
        host.enqueue_frame("work.receipt", {**id_b, "digest": orig["digest"], "outcome": "received"}, agent_id=agent["agentId"])
        host.enqueue_frame("work.settle", {**id_b, "outcome": "completed", "result": {"ok": True}}, agent_id=agent["agentId"])
        _, replies_b = host.flush_outbox()
        assert [r["payload"]["status"] for r in replies_b if r["type"] == "work.settled"] == ["ok"]

        return ScenarioResult(
            id=4, slug="lost_frames", title="Lost frames", status="PASS", mode="fixture",
            detail="lost work.settled resend returned duplicate; expired unreceipted offer re-offered with identical claimKey, workId, digest, and data",
            checks=[
                "lost work.settled -> resend -> duplicate",
                "unreceipted SSE replay preserves offer",
                "expired unreceipted offer re-offered with same claimKey",
            ],
        )
    finally:
        hub.close()


def _run_scenario_5_unknown(idle_seconds: float, timeout: float) -> ScenarioResult:
    hub = ReferenceHub(default_offer_ttl=0.15)
    hub.start()
    try:
        cred = hub.register_host()
        agent = hub.register_agent(cred)
        agent["config"] = {"declaration": 1}
        durable_store = DurableHostStore()

        # Process generation 1: receipt + start, then crash before confirming upstream outcome
        host1 = ReferenceHostClient(hub.port, cred, "unknown-host", store=durable_store, timeout=timeout)
        host1.connect([agent], emit_current_state=False)
        item = hub.enqueue_work(agent["agentId"], data={"text": "side-effecting call"}, offer_ttl=0.15)
        offer = host1.read_stream_frames(count=1, timeout=timeout, want_types={"work.offer"})[0]
        work = offer["payload"]
        identity = {"workId": work["workId"], "claimKey": work["claimKey"]}

        durable_store.record_ledger(work["claimKey"], {**identity, "agentId": agent["agentId"], "state": "running", "outcome": None})
        host1.enqueue_frame("work.receipt", {**identity, "digest": work["digest"], "outcome": "received"}, agent_id=agent["agentId"])
        host1.enqueue_frame("work.start", identity, agent_id=agent["agentId"])
        host1.flush_outbox()
        upstream_calls = 1  # External call initiated before crash

        # Process generation 2 restarts with same durable ledger
        restarted_agent = copy.deepcopy(agent)
        restarted_agent["instanceId"] = str(uuid.uuid4())
        host2 = ReferenceHostClient(hub.port, cred, "unknown-host", store=durable_store, timeout=timeout)
        welcome2 = host2.connect([restarted_agent], emit_current_state=False)
        verdicts = [v for v in welcome2["reconcile"] if v["claimKey"] == work["claimKey"]]
        assert len(verdicts) == 1 and verdicts[0]["verdict"] == "continue", verdicts

        # Host cannot confirm external effect -> MUST NOT retry upstream; settles unknown
        durable_store.record_ledger(work["claimKey"], {**identity, "agentId": agent["agentId"], "state": "done", "outcome": "unknown"})
        host2.enqueue_frame(
            "work.settle",
            {**identity, "outcome": "unknown", "reason": "execution_unconfirmed"},
            agent_id=agent["agentId"],
        )
        _, replies = host2.flush_outbox()
        settled = [r["payload"] for r in replies if r["type"] == "work.settled"]
        assert len(settled) == 1 and settled[0]["status"] == "ok"
        assert upstream_calls == 1

        # Reconnect again reporting done/unknown -> Hub replies settled (terminal)
        restarted_agent["unsettled"] = [{**identity, "state": "done", "outcome": "unknown"}]
        host3 = ReferenceHostClient(hub.port, cred, "unknown-host", store=durable_store, timeout=timeout)
        welcome3 = host3.connect([restarted_agent], emit_current_state=False)
        verdicts3 = [v for v in welcome3["reconcile"] if v["claimKey"] == work["claimKey"]]
        assert len(verdicts3) == 1 and verdicts3[0]["verdict"] == "settled", verdicts3

        # Grant extra credit and wait past offer_ttl -> MUST NOT automatically re-offer unknown work
        host3.enqueue_frame("credit.grant", {"channel": "delivery", "delta": 4}, agent_id=agent["agentId"])
        host3.flush_outbox()
        unexpected = host3.read_stream_frames(count=1, timeout=0.30, want_types={"work.offer"})
        assert unexpected == [], f"Unknown item was automatically re-offered: {unexpected}"
        assert hub.works[item["workId"]]["offers_sent"] == 1

        return ScenarioResult(
            id=5, slug="unknown", title="Unknown", status="PASS", mode="fixture",
            detail="crash after work.start reconciled as continue, settled unknown, terminal on reconnect, and never automatically re-offered",
            checks=[
                "crash after work.start -> hello reconcile -> continue",
                "settle unknown without retrying upstream",
                "reconnect reports verdict=settled",
                "no automatic re-offer after credit grant and TTL",
            ],
        )
    finally:
        hub.close()


def _run_scenario_6_credit(idle_seconds: float, timeout: float) -> ScenarioResult:
    hub = ReferenceHub()
    hub.start()
    try:
        cred = hub.register_host()
        agent_a = hub.register_agent(cred)
        agent_b = hub.register_agent(cred)
        for a in (agent_a, agent_b):
            a["config"] = {"declaration": 1}
            a["credits"] = {"delivery": 2, "control": 4, "runtime": 4, "interaction": 4}

        # Queue 3 items per agent (6 total)
        for i in range(3):
            hub.enqueue_work(agent_a["agentId"], data={"agent": "a", "idx": i})
            hub.enqueue_work(agent_b["agentId"], data={"agent": "b", "idx": i})

        host = ReferenceHostClient(hub.port, cred, "credit-host", timeout=timeout)
        host.connect([agent_a, agent_b], emit_current_state=False)

        offers = host.read_stream_frames(count=4, timeout=timeout, want_types={"work.offer"})
        assert len(offers) == 4
        order = [o["agentId"] for o in offers]
        work_ids = {o["payload"]["workId"] for o in offers}
        assert set(order) == {agent_a["agentId"], agent_b["agentId"]}
        assert order[:2] == order[2:], f"Expected strict round-robin, got {order}"
        assert len(work_ids) == 4

        # Both agents now have 0 delivery credit -> no 5th offer may arrive
        exhausted = host.read_stream_frames(count=1, timeout=0.20, want_types={"work.offer"})
        assert exhausted == [], f"Offer arrived while credit exhausted: {exhausted}"

        # §5.4: work.receipt and work.settle MUST succeed even at zero credit
        first_offer = offers[0]
        first_id = {"workId": first_offer["payload"]["workId"], "claimKey": first_offer["payload"]["claimKey"]}
        host.enqueue_frame("work.receipt", {**first_id, "digest": first_offer["payload"]["digest"], "outcome": "received"}, agent_id=first_offer["agentId"])
        host.enqueue_frame("work.settle", {**first_id, "outcome": "completed", "result": {"ok": True}}, agent_id=first_offer["agentId"])
        _, zero_credit_replies = host.flush_outbox()
        assert [r["payload"]["status"] for r in zero_credit_replies if r["type"] == "work.settled"] == ["ok"]

        # Grant +1 delivery credit ONLY to the second agent -> 5th offer MUST belong to second agent
        second_agent = order[1]
        host.enqueue_frame("credit.grant", {"channel": "delivery", "delta": 1}, agent_id=second_agent)
        host.flush_outbox()
        fifth = host.read_stream_frames(count=1, timeout=timeout, want_types={"work.offer"})
        assert len(fifth) == 1
        assert fifth[0]["agentId"] == second_agent
        assert fifth[0]["payload"]["workId"] not in work_ids

        # No 6th offer since both are back at 0 credit
        exhausted2 = host.read_stream_frames(count=1, timeout=0.15, want_types={"work.offer"})
        assert exhausted2 == []

        return ScenarioResult(
            id=6, slug="credit", title="Credit", status="PASS", mode="fixture",
            detail="round-robin across agents, credit exhaustion stops offers, zero-credit receipt/settle accepted, and targeted credit.grant releases next offer",
            checks=[
                "round-robin across two agents",
                "credit exhaustion blocks further offers",
                "receipt and settle accepted at zero credit",
                "targeted credit.grant releases offer only for granted agent",
            ],
        )
    finally:
        hub.close()


def _run_scenario_7_configuration(idle_seconds: float, timeout: float) -> ScenarioResult:
    hub = ReferenceHub()
    hub.start()
    try:
        cred = hub.register_host()
        agent = hub.register_agent(cred, configs={"capabilities": (2, {"maxUploadBytes": 1024})})
        # Report stale capabilities v1 and missing declaration
        agent["config"] = {"capabilities": 1}

        host = ReferenceHostClient(hub.port, cred, "config-host", timeout=timeout)
        host.connect([agent], emit_current_state=False)

        # 1. Catch-up at hello pushes declaration v1 and capabilities v2
        catchup = host.read_stream_frames(count=2, timeout=timeout, want_types={"config.set"})
        by_kind = {f["payload"]["kind"]: f["payload"] for f in catchup}
        assert set(by_kind) == {"declaration", "capabilities"}
        assert by_kind["declaration"]["version"] == 1
        assert by_kind["declaration"]["body"] == agent["declaration"]
        assert by_kind["capabilities"]["version"] == 2
        assert by_kind["capabilities"]["body"] == {"maxUploadBytes": 1024}

        for kind, doc in by_kind.items():
            host.store.save_config(agent["agentId"], kind, doc["version"], doc["body"])
            host.enqueue_frame("config.applied", {"agentId": agent["agentId"], "kind": kind, "version": doc["version"]}, agent_id=agent["agentId"])
        host.flush_outbox()

        # 2. Reconnect with up-to-date versions -> ZERO config.set frames replayed
        agent_current = copy.deepcopy(agent)
        agent_current["config"] = {"declaration": 1, "capabilities": 2}
        host.connect([agent_current], emit_current_state=False)
        unchanged = host.read_stream_frames(count=1, timeout=0.20, want_types={"config.set", "config.changed"})
        assert unchanged == [], f"Unchanged configs replayed on hello: {unchanged}"

        # 3. Mid-session update pushes ONLY the changed config kind
        hub.update_config(agent["agentId"], "capabilities", {"maxUploadBytes": 4096})
        pushed = host.read_stream_frames(count=1, timeout=timeout, want_types={"config.set"})
        assert len(pushed) == 1
        assert pushed[0]["payload"]["kind"] == "capabilities"
        assert pushed[0]["payload"]["version"] == 3
        assert pushed[0]["payload"]["body"] == {"maxUploadBytes": 4096}
        extra = host.read_stream_frames(count=1, timeout=0.15, want_types={"config.set"})
        assert extra == [], "Unchanged declaration must not be re-pushed"
        host.enqueue_frame("config.applied", {"agentId": agent["agentId"], "kind": "capabilities", "version": 3}, agent_id=agent["agentId"])
        host.flush_outbox()

        # 4. Large config (> 64 KiB) sends config.changed + HTTP fetch with If-None-Match
        large_body = {"blob": "x" * (LARGE_CONFIG_THRESHOLD_BYTES + 1024)}
        hub.update_config(agent["agentId"], "spaces", large_body)
        changed = host.read_stream_frames(count=1, timeout=timeout, want_types={"config.changed"})
        assert len(changed) == 1
        assert changed[0]["payload"]["kind"] == "spaces" and changed[0]["payload"]["version"] == 1
        st_fetch, raw_fetch, hdrs = host.raw_get(f"/api/v2/machine/config/{agent['agentId']}/spaces")
        assert st_fetch == 200 and json.loads(raw_fetch)["body"] == large_body
        etag = hdrs.get("etag")
        assert etag
        st_304, _, _ = host.raw_get(f"/api/v2/machine/config/{agent['agentId']}/spaces", headers={"If-None-Match": etag})
        assert st_304 == 304

        return ScenarioResult(
            id=7, slug="configuration", title="Configuration", status="PASS", mode="fixture",
            detail="hello version catch-up, zero replay when unchanged, mid-session config.set on change only, and >64 KiB config.changed + ETag fetch verified",
            checks=[
                "version catch-up at hello",
                "config.applied acknowledged",
                "unchanged config suppressed on reconnect",
                "mid-session config.set pushed on change only",
                "large config (>64 KiB) uses config.changed + If-None-Match",
            ],
        )
    finally:
        hub.close()


def _run_scenario_8_state(idle_seconds: float, timeout: float) -> ScenarioResult:
    hub = ReferenceHub()
    hub.start()
    try:
        cred = hub.register_host()
        agent = hub.register_agent(cred)
        agent["config"] = {"declaration": 1}
        aid = agent["agentId"]
        host = ReferenceHostClient(hub.port, cred, "state-host", timeout=timeout)
        welcome = host.connect([agent], emit_current_state=False)
        sid1 = welcome["sessionId"]

        durable_before = hub.durable_writes

        # 1. Initial publish sends state.set (rev=1)
        assert host.publish_state(aid, "ready", {"ready": True}) is True
        # 2. Publishing identical value repeatedly MUST NOT enqueue any frame
        assert host.publish_state(aid, "ready", {"ready": True}) is False
        assert host.publish_state(aid, "ready", {"ready": True}) is False
        # 3. Changed value sends state.set (rev=2)
        assert host.publish_state(aid, "ready", {"ready": False}) is True
        host.flush_outbox()

        sent_states = [f for f in hub.received_upstream_frames[sid1] if f["type"] == "state.set"]
        assert len(sent_states) == 2, f"Expected 2 state.set frames (deduped unchanged), got {len(sent_states)}"
        assert [f["payload"]["rev"] for f in sent_states] == [1, 2]
        assert hub.states[(aid, "ready")] == {"value": {"ready": False}, "rev": 2}

        # 4. Lower/stale rev does not overwrite higher rev
        host.enqueue_frame("state.set", {"agentId": aid, "key": "ready", "value": {"ready": True}, "rev": 1}, agent_id=aid)
        host.flush_outbox()
        assert hub.states[(aid, "ready")] == {"value": {"ready": False}, "rev": 2}

        # 5. state.set is non-durable (zero durable writes)
        assert hub.durable_writes == durable_before, "state.set must not produce durable writes"

        # 6. On new session, host sends full current state once after welcome
        welcome2 = host.connect([agent], emit_current_state=True)
        host.flush_outbox()
        s2_states = [f for f in hub.received_upstream_frames[welcome2["sessionId"]] if f["type"] == "state.set"]
        assert len(s2_states) == 1 and s2_states[0]["payload"]["value"] == {"ready": False}

        # 7. state.clear removes key explicitly with zero durable writes
        host.clear_state(aid, "ready")
        host.flush_outbox()
        assert (aid, "ready") not in hub.states
        assert hub.durable_writes == durable_before

        return ScenarioResult(
            id=8, slug="state", title="State", status="PASS", mode="fixture",
            detail="unchanged state.set suppressed, rev monotonicity preserved, new-session full sync once, state.clear works, and 0 durable writes",
            checks=[
                "unchanged values not re-sent",
                "changed values increment rev",
                "stale lower rev ignored by Hub",
                "new session sends current state once",
                "state.clear removes key; zero durable writes",
            ],
        )
    finally:
        hub.close()


def _run_scenario_9_streaming(idle_seconds: float, timeout: float) -> ScenarioResult:
    hub = ReferenceHub()
    hub.start()
    try:
        cred = hub.register_host()
        agent = hub.register_agent(cred)
        agent["config"] = {"declaration": 1}
        aid = agent["agentId"]
        conv_id = str(uuid.uuid4())
        host = ReferenceHostClient(hub.port, cred, "streaming-host", timeout=timeout)
        host.connect([agent], emit_current_state=False)

        now_clock = [100.0]

        def send_delta(payload: Dict[str, Any]) -> None:
            host.enqueue_frame("draft.delta", payload, agent_id=aid)
            host.flush_outbox()

        def send_commit(payload: Dict[str, Any]) -> None:
            host.enqueue_frame("message.commit", payload, agent_id=aid, durable_commit=True)
            host.flush_outbox()

        writer = StreamingWriter(
            aid,
            conv_id,
            send_delta,
            send_commit,
            commit_interval_s=1.0,
            commit_bytes=COMMIT_BYTES_THRESHOLD,
            clock=lambda: now_clock[0],
        )
        # UUIDv7 check
        parsed_uuid = uuid.UUID(writer.message_id)
        assert parsed_uuid.version == 7, f"Expected UUIDv7 messageId, got v{parsed_uuid.version}"

        # 1. Small draft.delta (< 16 KiB, < 1s) produces ZERO durable writes and NO commit
        durable_before = hub.durable_writes
        assert writer.append("Hello ") is None
        assert hub.durable_writes == durable_before, "draft.delta must not be persisted"
        assert writer.message_id not in hub.messages
        assert hub.drafts[writer.message_id]["text"] == "Hello "

        # 2. Crossing 16 KiB uncommitted text triggers automatic non-final commit (rev 1)
        c1 = writer.append("A" * COMMIT_BYTES_THRESHOLD)
        assert c1 is not None and c1["revision"] == 1 and c1["final"] is False
        assert hub.messages[writer.message_id]["final"] is False

        # 3. Segment / tool boundary triggers non-final commit (rev 2)
        assert writer.append(" [tool]") is None
        c2 = writer.boundary()
        assert c2 is not None and c2["revision"] == 2 and c2["final"] is False
        assert hub.messages[writer.message_id]["final"] is False

        # 4. Elapsed >= 1.0 s triggers time-cadence non-final commit (rev 3)
        assert writer.append(" timed") is None
        now_clock[0] += 1.05
        c3 = writer.tick()
        assert c3 is not None and c3["revision"] == 3 and c3["final"] is False
        assert hub.messages[writer.message_id]["final"] is False

        # 5. Final commit marks message complete (rev 4) with write-once artifact metadata
        artifact = [{"attachmentId": "att-1", "kind": "interactive_app", "title": "Chart"}]
        c4 = writer.finish(extra_body={"attachmentArtifacts": artifact})
        assert c4["revision"] == 4 and c4["final"] is True
        assert hub.messages[writer.message_id]["final"] is True
        commits_before_retry = hub.messages[writer.message_id]["commit_count"]
        durable_before_retry = hub.durable_writes

        # 6. Idempotent commit retry: exact replay of (messageId, revision=4) succeeds with zero duplicate writes
        host.enqueue_frame("message.commit", c4, agent_id=aid)
        _, retry_replies = host.flush_outbox()
        assert not any(r["type"] == "error" for r in retry_replies)
        assert hub.messages[writer.message_id]["commit_count"] == commits_before_retry
        assert hub.durable_writes == durable_before_retry

        # 7. Conflicting write-once artifact metadata on same (messageId, revision) returns conflict
        bad_replay = copy.deepcopy(c4)
        bad_replay["body"]["attachmentArtifacts"] = [{"attachmentId": "att-1", "kind": "interactive_app", "title": "Mutated"}]
        host.enqueue_frame("message.commit", bad_replay, agent_id=aid)
        _, conflict_replies = host.flush_outbox()
        assert any(r["type"] == "error" and r["payload"]["code"] == "conflict" for r in conflict_replies)

        return ScenarioResult(
            id=9, slug="streaming", title="Streaming", status="PASS", mode="fixture",
            detail="UUIDv7 messageId, non-durable draft.delta, all 4 commit cadence triggers (16 KiB, boundary, 1s, final), idempotent retry, and artifact conflict verified",
            checks=[
                "draft.delta non-durable with UUIDv7 messageId",
                "16 KiB uncommitted text triggers commit",
                "segment/tool boundary triggers commit",
                "1s cadence triggers commit",
                "final:true completes message; idempotent retry creates no duplicate",
                "conflicting attachmentArtifacts rejected",
            ],
        )
    finally:
        hub.close()


def _run_scenario_10_operations(idle_seconds: float, timeout: float) -> ScenarioResult:
    hub = ReferenceHub(unimplemented_ops={"sticker.create", "media.speech.create"})
    hub.start()
    try:
        cred = hub.register_host()
        agent = hub.register_agent(cred)
        agent["config"] = {"declaration": 1}
        aid = agent["agentId"]
        host = ReferenceHostClient(hub.port, cred, "ops-host", timeout=timeout)
        host.connect([agent], emit_current_state=False)

        # 1. Write-op idempotency: same idempotencyKey with different callIds returns identical result
        idem_key = str(uuid.uuid4())
        call1, call2 = str(uuid.uuid4()), str(uuid.uuid4())
        durable_before = hub.durable_writes
        host.enqueue_frame("op.call", {"callId": call1, "op": "conversation.create", "idempotencyKey": idem_key, "args": {"title": "Demo"}}, agent_id=aid)
        host.flush_outbox()
        assert hub.durable_writes == durable_before + 1
        res1 = host.op_results[call1]
        assert res1["ok"] is True and res1["result"]["conversationId"]

        host.enqueue_frame("op.call", {"callId": call2, "op": "conversation.create", "idempotencyKey": idem_key, "args": {"title": "Demo"}}, agent_id=aid)
        host.flush_outbox()
        assert hub.durable_writes == durable_before + 1, "Idempotent replay must not persist a second record"
        res2 = host.op_results[call2]
        assert res2["ok"] is True and res2["result"] == res1["result"]

        # GET /api/v2/machine/ops/{idempotencyKey} lookup (done vs unknown, 0 durable writes)
        st_done, raw_done, _ = host.raw_get(f"/api/v2/machine/ops/{idem_key}")
        assert st_done == 200 and json.loads(raw_done) == {"status": "done", "result": res1["result"]}
        st_unk, raw_unk, _ = host.raw_get(f"/api/v2/machine/ops/{uuid.uuid4()}")
        assert st_unk == 200 and json.loads(raw_unk) == {"status": "unknown"}
        assert hub.durable_writes == durable_before + 1

        # Write op missing idempotencyKey is rejected
        call_no_key = str(uuid.uuid4())
        host.enqueue_frame("op.call", {"callId": call_no_key, "op": "conversation.create", "args": {}}, agent_id=aid)
        host.flush_outbox()
        assert host.op_results[call_no_key]["ok"] is False

        # 2. Read ops take no idempotencyKey and produce ZERO durable writes
        durable_before_reads = hub.durable_writes
        read_call = str(uuid.uuid4())
        host.enqueue_frame("op.call", {"callId": read_call, "op": "delegation.list", "args": {}}, agent_id=aid)
        host.flush_outbox()
        assert host.op_results[read_call]["ok"] is True
        assert hub.durable_writes == durable_before_reads, "Read op must not persist records"

        # 3. Unimplemented spec op and retired mirror-sync ops return code="unavailable" (retryable=false),
        #    unknown op returns code="unknown_op" (all with zero durable writes)
        durable_before_errors = hub.durable_writes
        unimpl_call, unk_call = str(uuid.uuid4()), str(uuid.uuid4())
        host.enqueue_frame("op.call", {"callId": unimpl_call, "op": "sticker.create", "idempotencyKey": str(uuid.uuid4()), "args": {}}, agent_id=aid)
        host.enqueue_frame("op.call", {"callId": unk_call, "op": "conformance.undefined", "args": {}}, agent_id=aid)
        resolve_call, resolve_key = str(uuid.uuid4()), str(uuid.uuid4())
        host.enqueue_frame("op.call", {"callId": resolve_call, "op": "capability.resolve",
                                      "idempotencyKey": resolve_key, "args": {}}, agent_id=aid)
        retired_calls = []
        for retired_op in sorted(RETIRED_MIRROR_OPS):
            rcid = str(uuid.uuid4())
            retired_calls.append((retired_op, rcid))
            host.enqueue_frame("op.call", {"callId": rcid, "op": retired_op, "idempotencyKey": str(uuid.uuid4()), "args": {}}, agent_id=aid)
        host.flush_outbox()
        resolution = host.op_results[resolve_call]
        assert resolution["ok"] is False and "result" not in resolution
        assert resolution["error"]["code"] == "unavailable" and not resolution["error"]["retryable"]
        assert resolve_key not in hub.ops_by_key and (aid, resolve_key) not in hub.ops
        assert host.op_results[unimpl_call]["ok"] is False
        assert host.op_results[unimpl_call]["error"]["code"] == "unavailable"
        assert host.op_results[unimpl_call]["error"]["retryable"] is False
        assert host.op_results[unk_call]["ok"] is False
        assert host.op_results[unk_call]["error"]["code"] == "unknown_op"
        assert host.op_results[unk_call]["error"]["retryable"] is False
        for retired_op, rcid in retired_calls:
            rres = host.op_results[rcid]
            assert rres["ok"] is False, f"Retired op {retired_op} must fail"
            assert rres["error"]["code"] == "unavailable", f"Retired op {retired_op} must return unavailable"
            assert rres["error"]["retryable"] is False, f"Retired op {retired_op} must set retryable=false"
        assert hub.durable_writes == durable_before_errors, "Error and retired op rejections must not persist records"

        # 4. Unrecorded report op (op.report.v1): executes without idempotencyKey and persists no op record;
        #    passing idempotencyKey is rejected with bad_frame.
        durable_before_reports = hub.durable_writes
        rep_call = str(uuid.uuid4())
        host.enqueue_frame("op.call", {"callId": rep_call, "op": "coding.connect", "args": {"instanceId": str(uuid.uuid4())}}, agent_id=aid)
        host.flush_outbox()
        assert host.op_results[rep_call]["ok"] is True
        assert hub.durable_writes == durable_before_reports, "Report op must not persist op idempotency records"
        rep_bad_call = str(uuid.uuid4())
        bad_before = len(host.permanent_rejections)
        host.enqueue_frame("op.call", {"callId": rep_bad_call, "op": "coding.connect", "idempotencyKey": str(uuid.uuid4()), "args": {}}, agent_id=aid)
        host.flush_outbox()
        assert len(host.permanent_rejections) == bad_before + 1
        assert host.permanent_rejections[-1]["code"] == "bad_frame"

        # 5. Hub -> host rpc.call (§8.3): undeclared method rejected, declared method round-trip,
        #    and session disconnect immediately fails waiting rpc.call with unavailable.
        undeclared_rpc = hub.call_rpc(cred, "directories.browse", {"directoryId": "d1"}, timeout_ms=500)
        assert undeclared_rpc["ok"] is False and undeclared_rpc["error"]["code"] == "unavailable"

        host.connect([agent], emit_current_state=False, rpc_methods=["directories.browse"])
        rpc_reply_box: List[Dict[str, Any]] = []
        t_rpc = threading.Thread(
            target=lambda: rpc_reply_box.append(
                hub.call_rpc(cred, "directories.browse", {"directoryId": "d1"}, timeout_ms=2000)
            ),
            daemon=True,
        )
        t_rpc.start()
        rpc_frames = host.read_stream_frames(count=1, timeout=timeout, want_types={"rpc.call"})
        assert len(rpc_frames) == 1
        rpc_req = rpc_frames[0]["payload"]
        assert rpc_req["method"] == "directories.browse" and rpc_req["timeoutMs"] > 0
        host.enqueue_frame("rpc.result", {"callId": rpc_req["callId"], "ok": True, "result": {"entries": ["a"]}})
        host.flush_outbox()
        t_rpc.join(timeout=timeout)
        assert len(rpc_reply_box) == 1 and rpc_reply_box[0]["ok"] is True
        assert rpc_reply_box[0]["result"] == {"entries": ["a"]}

        rpc_disc_box: List[Dict[str, Any]] = []
        t_disc = threading.Thread(
            target=lambda: rpc_disc_box.append(
                hub.call_rpc(cred, "directories.browse", {"directoryId": "d2"}, timeout_ms=2000)
            ),
            daemon=True,
        )
        t_disc.start()
        disc_frames = host.read_stream_frames(count=1, timeout=timeout, want_types={"rpc.call"})
        assert len(disc_frames) == 1
        hub.disconnect_session(host.session_id)
        t_disc.join(timeout=timeout)
        assert len(rpc_disc_box) == 1 and rpc_disc_box[0]["ok"] is False
        assert rpc_disc_box[0]["error"]["code"] == "unavailable"

        return ScenarioResult(
            id=10, slug="operations", title="Operations", status="PASS", mode="fixture",
            detail="write-op idempotency + /ops lookup, zero-persistence read & report ops, unavailable (retryable=false) for unimplemented & retired mirror-sync ops, unknown_op, and rpc.call disconnect semantics verified",
            checks=[
                "write-op idempotency returns first result without duplicate write",
                "GET /api/v2/machine/ops/{key} returns done/unknown with zero writes",
                "read op executes with zero durable writes",
                "report op (op.report.v1) executes without idempotencyKey and rejects idempotencyKey with bad_frame",
                "unimplemented op returns unavailable with retryable=false (never fake success)",
                "retired mirror-sync ops return unavailable with retryable=false and zero writes",
                "unknown op returns unknown_op",
                "rpc.call enforces declared rpcMethods, completes roundtrip, and fails immediately with unavailable on disconnect",
            ],
        )
    finally:
        hub.close()


def _run_scenario_11_local_transport(idle_seconds: float, timeout: float) -> ScenarioResult:
    hub = ReferenceHub()
    hub.start()
    tmp_root = "/tmp" if os.path.isdir("/tmp") else None
    with tempfile.TemporaryDirectory(prefix="ncp2-", dir=tmp_root) as tmpdir:
        os.chmod(tmpdir, 0o700)
        sock_path = os.path.join(tmpdir, "core.sock")
        secret = "core-secret-" + uuid.uuid4().hex
        store = DurableHostStore()
        cred = hub.register_host()
        agent1 = hub.register_agent(cred)
        agent2 = hub.register_agent(cred)
        for a in (agent1, agent2):
            a["config"] = {"declaration": 1}

        core = LocalTransportCore(hub.port, cred, "local-core", sock_path, secret, store=store, timeout=timeout)
        conn1: Optional[LocalConnectorClient] = None
        conn2: Optional[LocalConnectorClient] = None
        conn2_reconnected: Optional[LocalConnectorClient] = None
        try:
            core.start()
            initial_hub_session = core.host.session_id

            # 1. Secret check: wrong secret and missing secret MUST be rejected
            for bad_secret in ("wrong-secret", ""):
                bad_client = LocalConnectorClient(sock_path, bad_secret, agent1, timeout=timeout)
                rejected = False
                try:
                    bad_client.connect()
                except (PermissionError, ConnectionError):
                    rejected = True
                finally:
                    bad_client.close()
                assert rejected, f"Core accepted invalid secret {bad_secret!r}"

            # 2. Multiplexing: two connectors attach to ONE Core & ONE Hub Stream
            conn1 = LocalConnectorClient(sock_path, secret, agent1, timeout=timeout)
            w1 = conn1.connect()
            assert w1["agents"][0]["accepted"] is True

            conn2 = LocalConnectorClient(sock_path, secret, agent2, timeout=timeout)
            w2 = conn2.connect()
            assert w2["agents"][0]["accepted"] is True
            assert core.host.session_id == initial_hub_session, "Multiplexing must reuse one Hub Stream session"

            # 3. Ledger ownership & strict ordering: no upstream call before work.start is acknowledged
            item1 = hub.enqueue_work(agent1["agentId"], data={"text": "for-agent-1"})
            offer1 = conn1.wait_for_frame("work.offer", timeout=timeout)
            assert offer1["agentId"] == agent1["agentId"]
            # Core MUST NOT send work.receipt to Hub before connector receipts on Local Transport
            assert item1["workId"] not in core.hub_receipts_sent
            # Agent 2 must not receive Agent 1's offer
            assert conn2.read_frame(timeout=0.10) is None

            w1_payload = offer1["payload"]
            conn1.send_and_wait_ack(
                "work.receipt",
                {"workId": w1_payload["workId"], "claimKey": w1_payload["claimKey"], "digest": w1_payload["digest"], "outcome": "received"},
            )
            # Core acknowledges locally first and forwards the receipt afterwards (§10).
            forward_deadline = time.monotonic() + timeout
            while item1["workId"] not in core.hub_receipts_sent and time.monotonic() < forward_deadline:
                time.sleep(0.005)
            assert item1["workId"] in core.hub_receipts_sent, "Core never forwarded work.receipt to Hub"
            assert store.ledger[w1_payload["claimKey"]]["state"] == "received"

            upstream_calls_1 = 0

            def upstream_1() -> Dict[str, Any]:
                nonlocal upstream_calls_1
                upstream_calls_1 += 1
                return {"handled": "agent1"}

            res1 = conn1.execute_after_start_ack(w1_payload["workId"], w1_payload["claimKey"], upstream_1)
            assert res1 == {"handled": "agent1"} and upstream_calls_1 == 1
            settled1 = conn1.wait_for_frame("work.settled", timeout=timeout)
            assert settled1["payload"]["status"] == "ok"

            # Verify strict timestamp ordering: ledger write -> Core ack -> Connector received ack -> upstream call
            t_ledger = [t for t, k, d in core.events if k == "core_ledger_wrote_running" and d["workId"] == item1["workId"]][0]
            t_core_ack = [t for t, k, d in core.events if k == "core_sent_ack" and d["agentId"] == agent1["agentId"] and t >= t_ledger][0]
            t_upstream = [t for t, k, d in conn1.events if k == "connector_called_upstream" and d["workId"] == item1["workId"]][0]
            assert t_ledger <= t_core_ack <= t_upstream, "Upstream call happened before Core durably acknowledged work.start"
            ack_latency = [d["ackLatencyS"] for _, k, d in conn1.events if k == "connector_called_upstream"][0]
            assert ack_latency < 0.10, f"Core ack exceeded 100ms budget: {ack_latency:.3f}s"

            # 4. Drop between work.start and its ack -> NO upstream call, ledger stays received,
            #    reconcile verdict is permit (NEVER unknown), and item starts cleanly on reconnect!
            item2 = hub.enqueue_work(agent2["agentId"], data={"text": "drop-before-ack"})
            offer2 = conn2.wait_for_frame("work.offer", timeout=timeout)
            w2_payload = offer2["payload"]
            conn2.send_and_wait_ack(
                "work.receipt",
                {"workId": w2_payload["workId"], "claimKey": w2_payload["claimKey"], "digest": w2_payload["digest"], "outcome": "received"},
            )
            assert store.ledger[w2_payload["claimKey"]]["state"] == "received"

            core.drop_before_work_start_ack.add(w2_payload["workId"])
            upstream_calls_2 = 0

            def upstream_2() -> Dict[str, Any]:
                nonlocal upstream_calls_2
                upstream_calls_2 += 1
                return {"handled": "agent2-after-permit"}

            dropped_result = conn2.execute_after_start_ack(w2_payload["workId"], w2_payload["claimKey"], upstream_2)
            assert dropped_result is None, "Connector must abort when connection drops before work.start ack"
            assert upstream_calls_2 == 0, "Upstream MUST NOT be called when work.start was never acknowledged"
            assert store.ledger[w2_payload["claimKey"]]["state"] == "received", "Ledger entry must remain received, never running/unknown"
            assert hub.works[item2["workId"]]["state"] == "received", "Hub work item must stay received, never unknown"
            conn2.close()
            conn2 = None

            # Connector 2 reconnects -> Core reconciles via agent.attach WITHOUT ending Hub session (§4.4)
            conn2_reconnected = LocalConnectorClient(sock_path, secret, {**agent2, "instanceId": str(uuid.uuid4())}, timeout=timeout)
            w2_rec = conn2_reconnected.connect()
            assert core.host.session_id == initial_hub_session, "Reconciling one connector must not end Hub session for sibling agents"
            verdicts = [v for v in w2_rec["reconcile"] if v["claimKey"] == w2_payload["claimKey"]]
            assert len(verdicts) == 1 and verdicts[0]["verdict"] == "permit", f"Expected permit verdict, got {verdicts}"

            # Under permit verdict, item IS startable and executes once cleanly
            res2 = conn2_reconnected.execute_after_start_ack(w2_payload["workId"], w2_payload["claimKey"], upstream_2)
            assert res2 == {"handled": "agent2-after-permit"} and upstream_calls_2 == 1
            settled2 = conn2_reconnected.wait_for_frame("work.settled", timeout=timeout)
            assert settled2["payload"]["status"] == "ok"
            assert hub.works[item2["workId"]]["state"] == "completed"

            # 5. Core config cache & state.set de-duplication (§10)
            durable_before_state = hub.durable_writes
            conn1.send_and_wait_ack("state.set", {"agentId": agent1["agentId"], "key": "ready", "value": {"ready": True}, "rev": 1})
            conn1.send_and_wait_ack("state.set", {"agentId": agent1["agentId"], "key": "ready", "value": {"ready": True}, "rev": 2})
            hub_state_frames = [
                f for f in hub.received_upstream_frames[initial_hub_session]
                if f["type"] == "state.set" and f.get("agentId") == agent1["agentId"]
            ]
            assert len(hub_state_frames) == 1, f"Core must de-duplicate unchanged state.set, saw {len(hub_state_frames)}"
            assert hub.durable_writes == durable_before_state

            return ScenarioResult(
                id=11, slug="local_transport", title="Local Transport", status="PASS", mode="fixture",
                detail="secret rejection, two-connector multiplexing on one Hub Stream, Core ledger ownership, durable work.start ack before upstream call, drop-before-ack -> permit (never unknown), and Core state dedup verified",
                checks=[
                    "bad/missing NILO_CORE_SECRET rejected",
                    "two connectors multiplexed on one Hub session",
                    "Core owns durable ledger and waits for connector receipt",
                    "Core writes ledger and sends ack (<100ms) before upstream call",
                    "drop between work.start and ack -> 0 upstream calls, ledger=received, reconcile=permit, completes once",
                    "Core deduplicates unchanged state.set before Hub upstream",
                ],
            )
        finally:
            for c in (conn1, conn2, conn2_reconnected):
                if c is not None:
                    c.close()
            core.close()
            hub.close()


def _run_scenario_12_outbox(idle_seconds: float, timeout: float) -> ScenarioResult:
    hub = ReferenceHub()
    hub.start()
    try:
        cred = hub.register_host()
        agent = hub.register_agent(cred)
        agent["config"] = {"declaration": 1}
        aid = agent["agentId"]
        store = DurableHostStore()
        host = ReferenceHostClient(hub.port, cred, "outbox-host", store=store, timeout=timeout)
        w1 = host.connect([agent], emit_current_state=False)
        sid1 = w1["sessionId"]

        # 1. Permanently rejected frame between two valid ones does NOT stop the second
        item = hub.enqueue_work(aid, data={"text": "outbox work"})
        offer = host.read_stream_frames(count=1, timeout=timeout, want_types={"work.offer"})[0]
        work = offer["payload"]
        identity = {"workId": work["workId"], "claimKey": work["claimKey"]}

        f_receipt = host.enqueue_frame("work.receipt", {**identity, "digest": work["digest"], "outcome": "received"}, agent_id=aid)
        f_bad = host.enqueue_frame("conformance.unknown", {}, agent_id=aid)
        f_start = host.enqueue_frame("work.start", identity, agent_id=aid)
        _, replies_perm = host.flush_outbox()
        errs = [r["payload"] for r in replies_perm if r["type"] == "error"]
        assert len(errs) == 1 and errs[0]["refSeq"] == f_bad["seq"] and errs[0]["code"] == "unknown_type"
        assert hub.works[item["workId"]]["state"] == "running", "Second valid frame after permanent rejection was not applied"
        assert host.outbox == []
        # Ensure permanently rejected frame is not resent on next flush
        host.enqueue_frame("work.settle", {**identity, "outcome": "completed", "result": {"ok": True}}, agent_id=aid)
        host.flush_outbox()
        unknown_sent = [f for f in hub.received_upstream_frames[sid1] if f["type"] == "conformance.unknown"]
        assert len(unknown_sent) == 1, "Permanently rejected frame must never be resent"

        # 2. Deferred frame is resent after retryAfterMs (and trailing frame waits behind it)
        hub.add_defer_rule("op.call", retry_after_ms=80, code="rate_limited")
        call_deferred = str(uuid.uuid4())
        idem_deferred = str(uuid.uuid4())
        call_trailing = str(uuid.uuid4())
        host.enqueue_frame("state.set", {"agentId": aid, "key": "ready", "value": {"ready": True}, "rev": 1}, agent_id=aid)
        host.enqueue_frame("op.call", {"callId": call_deferred, "op": "conversation.create", "idempotencyKey": idem_deferred, "args": {"title": "deferred"}}, agent_id=aid, durable_write_op=True)
        host.enqueue_frame("op.call", {"callId": call_trailing, "op": "delegation.list", "args": {}}, agent_id=aid)
        t_defer_start = time.monotonic()
        host.flush_outbox()
        t_defer_elapsed = time.monotonic() - t_defer_start
        assert len(host.deferred_events) >= 1 and host.deferred_events[0]["retryAfterMs"] == 80
        assert t_defer_elapsed >= 0.075, f"Host retried deferred frame too early: {t_defer_elapsed:.3f}s"
        assert host.op_results[call_deferred]["ok"] is True
        assert host.op_results[call_trailing]["ok"] is True

        # Also check whole-batch HTTP 429 deferral with Retry-After (§3.4)
        hub.add_defer_rule("op.call", retry_after_ms=60, http_429=True)
        call_429 = str(uuid.uuid4())
        host.enqueue_frame("op.call", {"callId": call_429, "op": "delegation.list", "args": {}}, agent_id=aid)
        t_429_start = time.monotonic()
        host.flush_outbox()
        assert (time.monotonic() - t_429_start) >= 0.055
        assert any(ev.get("http429") for ev in host.deferred_events)
        assert host.op_results[call_429]["ok"] is True

        # 3. Late POST from taken-over session (empty keepalive + non-empty) gets stale_session & applies nothing
        # First queue old-session ephemeral + durable frames BEFORE takeover to test part 4 as well!
        pending_mid = make_uuid7()
        pending_conv = str(uuid.uuid4())
        pending_commit = {
            "messageId": pending_mid,
            "conversationId": pending_conv,
            "revision": 1,
            "final": True,
            "body": {"text": "durable commit across session reset"},
        }
        pending_write_call = str(uuid.uuid4())
        pending_write_key = str(uuid.uuid4())
        pending_write_op = {
            "callId": pending_write_call,
            "op": "conversation.create",
            "idempotencyKey": pending_write_key,
            "args": {"title": "durable op across session reset"},
        }
        # Populate old-session outbox with ephemeral frames + durable commit + durable write op
        host.enqueue_frame("state.set", {"agentId": aid, "key": "activity:" + pending_conv, "value": {"state": "stale"}, "rev": 1}, agent_id=aid)
        host.enqueue_frame("draft.delta", {"messageId": pending_mid, "conversationId": pending_conv, "offset": 0, "text": "stale-delta"}, agent_id=aid)
        host.enqueue_frame("telemetry", {"batch": [{"metric": "old", "value": 1}]}, agent_id=aid)
        host.enqueue_frame("message.commit", pending_commit, agent_id=aid, durable_commit=True)
        host.enqueue_frame("op.call", pending_write_op, agent_id=aid, durable_write_op=True)

        # Another session takes over the same host credential
        taker = ReferenceHostClient(hub.port, cred, "outbox-host-taker", timeout=timeout)
        w_taker = taker.connect([agent], emit_current_state=False)
        assert w_taker["sessionEpoch"] > w1["sessionEpoch"]

        # Late empty keepalive on old session -> 409 stale_session
        st_empty, rep_empty, _ = host._raw_post([], session_id=sid1)
        assert st_empty == 409 and rep_empty["error"]["code"] == "stale_session"

        # Late non-empty POST on old session -> 409 stale_session and APPLIES NOTHING
        durable_before_stale = hub.durable_writes
        stale_commit_mid = make_uuid7()
        st_nonempty, rep_nonempty, _ = host._raw_post(
            [make_frame("message.commit", 99, 1, {
                "messageId": stale_commit_mid, "conversationId": pending_conv,
                "revision": 1, "final": True, "body": {"text": "must not apply"},
            }, agent_id=aid)],
            session_id=sid1,
        )
        assert st_nonempty == 409 and rep_nonempty["error"]["code"] == "stale_session"
        assert stale_commit_mid not in hub.messages
        assert hub.durable_writes == durable_before_stale

        # 4. Now host flushes its old-session outbox, gets stale_session, discards old session frames,
        #    re-handshakes with new hello, and sends NO old-session ephemeral frames while pending
        #    commits and write operations arrive ONCE under the new session!
        status_after, _ = host.flush_outbox(auto_reconnect_on_stale=True)
        assert status_after == 200
        sid_new = host.session_id
        assert sid_new is not None and sid_new not in (sid1, w_taker["sessionId"])

        new_session_frames = hub.received_upstream_frames[sid_new]
        new_types = [f["type"] for f in new_session_frames]
        assert new_types[0] == "hello"
        # Old-session seqs / ephemeral frames must NEVER appear on the new session
        assert "state.set" not in new_types, f"Old-session state.set leaked into new session: {new_types}"
        assert "draft.delta" not in new_types, f"Old-session draft.delta leaked into new session: {new_types}"
        assert "telemetry" not in new_types, f"Old-session telemetry leaked into new session: {new_types}"
        assert [f["seq"] for f in new_session_frames] == list(range(1, len(new_session_frames) + 1))

        # Pending commit and write op each arrived ONCE under the new session
        commits_on_new = [f for f in new_session_frames if f["type"] == "message.commit" and f["payload"]["messageId"] == pending_mid]
        ops_on_new = [f for f in new_session_frames if f["type"] == "op.call" and f["payload"].get("idempotencyKey") == pending_write_key]
        assert len(commits_on_new) == 1
        assert len(ops_on_new) == 1
        assert pending_mid in hub.messages and hub.messages[pending_mid]["commit_count"] == 1
        assert host.op_results[pending_write_call]["ok"] is True
        assert (aid, pending_write_key) in hub.ops
        assert store.pending_commits == {} and store.pending_write_ops == {}

        return ScenarioResult(
            id=12, slug="outbox", title="Outbox", status="PASS", mode="fixture",
            detail="permanent rejection skipped without blocking trailing frame, deferred frame resent after retryAfterMs, late empty/non-empty stale_session applied nothing, and new hello discarded old frames while delivering pending commit & write op once",
            checks=[
                "permanent rejection between valid frames does not block second",
                "deferred frame resent after retryAfterMs",
                "late empty & non-empty POST get stale_session and apply nothing",
                "new hello sends no old-session ephemeral frames",
                "pending message.commit and write op.call arrive once under new session",
            ],
        )
    finally:
        hub.close()


_FIXTURE_RUNNERS: Dict[str, Callable[[float, float], ScenarioResult]] = {
    "handshake": _run_scenario_1_handshake,
    "idle": _run_scenario_2_idle,
    "delivery": _run_scenario_3_delivery,
    "lost_frames": _run_scenario_4_lost_frames,
    "unknown": _run_scenario_5_unknown,
    "credit": _run_scenario_6_credit,
    "configuration": _run_scenario_7_configuration,
    "state": _run_scenario_8_state,
    "streaming": _run_scenario_9_streaming,
    "operations": _run_scenario_10_operations,
    "local_transport": _run_scenario_11_local_transport,
    "outbox": _run_scenario_12_outbox,
}


def run_fixture_conformance(
    *,
    selected: Optional[Sequence[str]] = None,
    idle_seconds: float = 0.35,
    timeout: float = 10.0,
) -> List[ScenarioResult]:
    """Run all (or selected) NCP 2.0 Section 11 scenarios against the offline fixture."""
    slugs = list(selected) if selected is not None else [slug for _, slug, _ in SCENARIOS]
    results: List[ScenarioResult] = []
    for slug in slugs:
        num, _, title = SCENARIO_BY_SLUG[slug]
        runner = _FIXTURE_RUNNERS[slug]
        try:
            results.append(runner(idle_seconds, timeout))
        except Exception as exc:
            results.append(
                ScenarioResult(
                    id=num,
                    slug=slug,
                    title=title,
                    status="FAIL",
                    mode="fixture",
                    detail=f"{type(exc).__name__}: {exc}",
                )
            )
    return results
