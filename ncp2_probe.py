# SPDX-License-Identifier: MIT
"""Probe an isolated live NCP 2.0 peer over loopback HTTP/SSE (and optional Local Transport).

All results emitted by this module come strictly from probing an external peer
(mode="live"). Scenarios whose prerequisites or peer hooks are not configured
are reported as SKIP rather than substituted with offline fixture results.
"""

from __future__ import annotations

import datetime
import http.client
import json
import os
import socket
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
import uuid

from ncp2_fixture import RETIRED_MIRROR_OPS, SCENARIOS, SCENARIO_BY_SLUG, ScenarioResult, make_uuid7


def frame(kind: str, seq: int, ack: int, payload: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "v": 2,
        "type": kind,
        "seq": seq,
        "ack": ack,
        "ts": time.time_ns() // 1_000_000,
        "payload": payload,
    }


def _env_flag(name: str) -> bool:
    return os.environ.get(name) == "1"


def _parse_op_env(raw: str, default_op: Optional[str] = None) -> Tuple[str, Dict[str, Any]]:
    raw = raw.strip()
    if raw == "1" and default_op:
        return default_op, {}
    if raw.startswith("{"):
        parsed = json.loads(raw)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("op"), str):
            raise ValueError("Operation JSON must be an object with string 'op'")
        return parsed["op"], dict(parsed.get("args") or {})
    return raw, {}


def check_idle(
    port: int,
    token: str,
    session: str,
    post: Callable[..., Tuple[int, Dict[str, Any]]],
    duration: float = 300.0,
    keepalive_interval: Optional[float] = None,
) -> Tuple[int, int]:
    """Observe idle SSE comments and upstream keepalives for `duration` seconds."""
    if duration <= 0:
        raise ValueError("Idle duration must be positive")
    if keepalive_interval is None:
        keepalive_interval = 30.0 if duration >= 60.0 else max(0.05, duration / 4.0)
    min_comments = max(1, int(duration // 20) - 1) if duration >= 60.0 else 2
    stream_timeout = 45.0 if duration >= 60.0 else max(5.0, duration * 2.0)

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=stream_timeout)
    stopped = threading.Event()
    failures: List[Exception] = []
    keepalives = 0

    def keepalive() -> None:
        nonlocal keepalives
        while not stopped.wait(keepalive_interval):
            try:
                status, reply = post([], session)
                if status != 200 or reply["ack"] != 1 or reply["frames"]:
                    raise ValueError("Unexpected idle upstream response")
                keepalives += 1
            except (OSError, ValueError, KeyError, http.client.HTTPException) as error:
                failures.append(error)
                return

    thread = threading.Thread(target=keepalive, daemon=True)
    thread.start()
    comments = 0
    try:
        conn.request(
            "GET",
            "/api/v2/machine/stream",
            headers={
                "Authorization": "Bearer " + token,
                "X-Nilo-Session": session,
                "Last-Event-ID": "1",
                "Accept": "text/event-stream",
            },
        )
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("Idle stream refused")
        start = time.monotonic()
        while time.monotonic() - start < duration:
            line = response.readline(8193)
            if not line or len(line) > 8192 or (line.strip() and not line.startswith(b":")):
                raise ValueError("Non-keepalive traffic or closed idle stream")
            if line.startswith(b":"):
                comments += 1
            if failures:
                raise ValueError("Idle keepalive failed") from failures[0]
        if comments < min_comments:
            raise ValueError(f"Insufficient keepalive comments ({comments} < {min_comments})")
    finally:
        stopped.set()
        conn.close()
        thread.join(timeout=5.0)
    if failures:
        raise ValueError("Idle keepalive failed") from failures[0]
    return comments, keepalives


def _probe_live_local_transport(
    sock_path: str,
    secret: str,
    agent_desc: Dict[str, Any],
    timeout: float,
) -> List[str]:
    """Probe a live Core Local Transport socket for secret enforcement and valid handshake."""
    checks: List[str] = []

    def attempt(use_secret: str) -> Optional[Dict[str, Any]]:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(sock_path)
            hello = frame(
                "hello",
                1,
                0,
                {
                    "hostId": "conformance-connector-" + agent_desc["agentId"],
                    "hostKind": "connector",
                    "hostVersion": "2.0.0",
                    "hostGeneration": str(uuid.uuid4()),
                    "secret": use_secret,
                    "agents": [agent_desc],
                },
            )
            sock.sendall((json.dumps(hello) + "\n").encode("utf-8"))
            buf = b""
            while b"\n" not in buf:
                chunk = sock.recv(65536)
                if not chunk:
                    return None
                buf += chunk
            line, _ = buf.split(b"\n", 1)
            return json.loads(line.decode("utf-8"))
        finally:
            sock.close()

    bad = attempt("invalid-" + uuid.uuid4().hex)
    if bad is not None and bad.get("type") == "welcome":
        if any(a.get("accepted") is True for a in (bad.get("payload") or {}).get("agents", [])):
            raise ValueError("Core accepted an invalid Local Transport secret")
    checks.append("invalid local transport secret rejected")

    good = attempt(secret)
    if good is None or good.get("type") != "welcome":
        raise ValueError("Core did not return welcome for valid Local Transport secret")
    agents = (good.get("payload") or {}).get("agents") or []
    if not any(a.get("agentId") == agent_desc["agentId"] and a.get("accepted") is True for a in agents):
        raise ValueError("Core did not accept connector agent on Local Transport")
    checks.append("valid secret accepted with welcome")
    return checks


def run_live_conformance(
    port: int,
    timeout: float,
    *,
    selected: Optional[Sequence[str]] = None,
    idle_seconds: Optional[float] = None,
) -> List[ScenarioResult]:
    """Run Section 11 conformance checks against a live loopback peer.

    Returns one ScenarioResult per selected (or all 12) scenarios, strictly
    tagged mode="live" with PASS / SKIP / FAIL.
    """
    token = os.environ.get("NCP2_TEST_CREDENTIAL")
    host = os.environ.get("NCP2_TEST_HOST_ID")
    if not token or not host:
        raise ValueError("Provide NCP2_TEST_CREDENTIAL and NCP2_TEST_HOST_ID for an isolated peer.")

    slug_list = list(selected) if selected is not None else [slug for _, slug, _ in SCENARIOS]
    wanted = set(slug_list)
    by_slug: Dict[str, ScenarioResult] = {}

    def record(slug: str, status: str, detail: str, checks: Optional[List[str]] = None) -> None:
        num, _, title = SCENARIO_BY_SLUG[slug]
        by_slug[slug] = ScenarioResult(
            id=num,
            slug=slug,
            title=title,
            status=status,
            mode="live",
            detail=detail,
            checks=list(checks or []),
        )

    def post(frames: List[Dict[str, Any]], session: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
        headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
        if session is not None:
            headers["X-Nilo-Session"] = session
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            conn.request("POST", "/api/v2/machine/up", json.dumps({"frames": frames}), headers)
            response = conn.getresponse()
            body = response.read(2**20 + 1)
            if len(body) > 2**20:
                raise ValueError("Oversized response")
            return response.status, json.loads(body)
        finally:
            conn.close()

    def get_json(path: str, extra_headers: Optional[Dict[str, str]] = None) -> Tuple[int, Dict[str, Any]]:
        headers = {"Authorization": "Bearer " + token}
        if extra_headers:
            headers.update(extra_headers)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            body = response.read(2**20 + 1)
            if len(body) > 2**20:
                raise ValueError("Oversized response")
            return response.status, json.loads(body)
        finally:
            conn.close()

    def hello(agents: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        payload = {
            "hostId": host,
            "hostKind": "core",
            "hostVersion": "2.0.0",
            "hostGeneration": str(uuid.uuid4()),
            "agents": agents or [],
        }
        status, reply = post([frame("hello", 1, 0, payload)])
        if status != 200 or reply["ack"] != 1:
            raise ValueError("Handshake failed")
        welcome = reply["frames"][0]
        if welcome["type"] != "welcome" or welcome["seq"] != 1 or welcome["v"] != 2:
            raise ValueError("Expected inline welcome")
        return welcome["payload"]

    def next_offer(
        session: str,
        after: int = 1,
        agent_id: Optional[str] = None,
        kind: str = "work.offer",
        current_config: Optional[str] = None,
        wait_timeout: Optional[float] = None,
        allow_timeout: bool = False,
    ) -> Optional[Dict[str, Any]]:
        eff_timeout = wait_timeout if wait_timeout is not None else timeout
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=eff_timeout)
        try:
            conn.request(
                "GET",
                "/api/v2/machine/stream",
                headers={
                    "Authorization": "Bearer " + token,
                    "X-Nilo-Session": session,
                    "Last-Event-ID": str(after),
                    "Accept": "text/event-stream",
                },
            )
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError(f"Expected event stream (got HTTP {response.status})")
            deadline = time.monotonic() + eff_timeout
            while time.monotonic() < deadline:
                try:
                    line = response.readline(2**20 + 1)
                except (socket.timeout, TimeoutError):
                    if allow_timeout:
                        return None
                    raise ValueError(f"Timed out waiting for {kind}")
                if not line or len(line) > 2**20:
                    if allow_timeout:
                        return None
                    raise ValueError("Invalid or truncated stream")
                if line.startswith(b"data:"):
                    offer = json.loads(line[5:])
                    if current_config and offer["type"] == "config.set" and offer["payload"]["kind"] == current_config:
                        raise ValueError("Current configuration replayed")
                    if offer["type"] == kind and (agent_id is None or offer.get("agentId") == agent_id):
                        return offer
            if allow_timeout:
                return None
            raise ValueError(f"Missing {kind}")
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Scenario 2: Idle (runs first while no queued work is active)
    # ------------------------------------------------------------------
    if "idle" in wanted:
        if _env_flag("NCP2_TEST_IDLE"):
            try:
                eff_idle = idle_seconds
                if eff_idle is None:
                    raw_idle = os.environ.get("NCP2_TEST_IDLE_SECONDS")
                    eff_idle = float(raw_idle) if raw_idle else 300.0
                idle_welcome = hello()
                comments, keepalives = check_idle(port, token, idle_welcome["sessionId"], post, duration=eff_idle)
                record(
                    "idle",
                    "PASS",
                    f"{eff_idle:.1f}s live idle stream passed ({comments} SSE comments, {keepalives} keepalives; verify server durable write delta externally)",
                    [f"duration={eff_idle:.1f}s", f"sse_comments={comments}", f"keepalives={keepalives}"],
                )
            except Exception as exc:
                record("idle", "FAIL", f"{type(exc).__name__}: {exc}")
        else:
            record("idle", "SKIP", "set NCP2_TEST_IDLE=1 to run the live idle stream and keepalive probe")

    # ------------------------------------------------------------------
    # Scenario 1: Handshake + baseline Outbox checks (takeover, stale_session, consecutive rejections)
    # ------------------------------------------------------------------
    outbox_checks: List[str] = []
    outbox_failed: Optional[str] = None
    if "handshake" in wanted or "outbox" in wanted:
        try:
            old = hello()
            current = hello()
            if old["sessionId"] == current["sessionId"] or old["sessionEpoch"] >= current["sessionEpoch"]:
                raise ValueError("Takeover failed")
            status, reply = post([], old["sessionId"])
            if status != 409 or reply["error"]["code"] != "stale_session":
                raise ValueError("Old keepalive accepted")
            status, reply = post([frame("conformance.unknown", 2, 1, {})], old["sessionId"])
            if status != 409 or reply["error"]["code"] != "stale_session":
                raise ValueError("Old nonempty batch accepted")
            conn_stream = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
            try:
                conn_stream.request(
                    "GET",
                    "/api/v2/machine/stream",
                    headers={
                        "Authorization": "Bearer " + token,
                        "X-Nilo-Session": old["sessionId"],
                        "Accept": "text/event-stream",
                    },
                )
                resp_stream = conn_stream.getresponse()
                if resp_stream.status != 409:
                    raise ValueError(f"Old stream GET accepted (HTTP {resp_stream.status})")
                rep_stream = json.loads(resp_stream.read(2**20 + 1))
                if rep_stream.get("error", {}).get("code") != "stale_session":
                    raise ValueError("Old stream GET did not return stale_session")
            finally:
                conn_stream.close()
            if "handshake" in wanted:
                record(
                    "handshake",
                    "PASS",
                    "hello/welcome, epoch takeover, and 409 stale_session on empty POST, non-empty POST, and stream GET passed",
                    ["hello/welcome", "epoch takeover", "409 stale_session on POST and GET"],
                )
            outbox_checks.append("late empty and non-empty POST rejected with 409 stale_session")

            # Consecutive permanent rejections must not stall batch processing
            status, reply = post([frame("conformance.unknown", i, 1, {}) for i in (2, 3)], current["sessionId"])
            if status != 200 or reply["ack"] != 3:
                raise ValueError("Batch stopped at permanent rejection")
            rejected = [
                f["payload"]["refSeq"]
                for f in reply["frames"]
                if f["type"] == "error" and f["payload"]["code"] == "unknown_type"
            ]
            if rejected != [2, 3]:
                raise ValueError("Missing or miscorrelated permanent rejection")
            outbox_checks.append("consecutive permanent rejections processed and correlated")
        except Exception as exc:
            if "handshake" in wanted and "handshake" not in by_slug:
                record("handshake", "FAIL", f"{type(exc).__name__}: {exc}")
            outbox_failed = f"{type(exc).__name__}: {exc}"

    # ------------------------------------------------------------------
    # Scenario 6: Credit & Round-Robin
    # ------------------------------------------------------------------
    if "credit" in wanted:
        credit_json = os.environ.get("NCP2_TEST_CREDIT_AGENTS")
        if credit_json:
            try:
                agents = json.loads(credit_json)
                if len(agents) != 2 or any(a["credits"]["delivery"] != 2 for a in agents):
                    raise ValueError("Credit fixture requires two agents with two slots each")
                ids = {a["agentId"] for a in agents}
                welcome = hello(agents)
                session = welcome["sessionId"]
                order: List[str] = []
                work_ids = set()
                cursor = 1
                for _ in range(4):
                    offered = next_offer(session, cursor)
                    assert offered is not None
                    cursor = offered["seq"]
                    order.append(offered["agentId"])
                    work_ids.add(offered["payload"]["workId"])
                if set(order) != ids or order[:2] != order[2:] or len(work_ids) != 4:
                    raise ValueError("Agents did not share offers round-robin")
                # Confirm credit exhaustion: no 5th offer before credit.grant
                premature = next_offer(session, cursor, wait_timeout=min(timeout, 0.35), allow_timeout=True)
                if premature is not None:
                    raise ValueError("Offer arrived while agent credit was exhausted")
                # Grant +1 delivery credit only to second agent; it must own the fifth offer
                grant = dict(frame("credit.grant", 2, cursor, {"channel": "delivery", "delta": 1}), agentId=order[1])
                status, reply = post([grant], session)
                if status != 200 or reply["ack"] != 2 or any(f["type"] == "error" for f in reply["frames"]):
                    raise ValueError("Credit grant failed")
                fifth = next_offer(session, cursor)
                assert fifth is not None
                if fifth["agentId"] != order[1] or fifth["payload"]["workId"] in work_ids:
                    raise ValueError("Exhausted credit was ignored")
                record(
                    "credit",
                    "PASS",
                    "two-agent round-robin offers, credit exhaustion hold, and targeted credit.grant passed",
                    ["round-robin across two agents", "credit exhaustion verified", "targeted credit.grant"],
                )
            except Exception as exc:
                record("credit", "FAIL", f"{type(exc).__name__}: {exc}")
        else:
            record("credit", "SKIP", "set NCP2_TEST_CREDIT_AGENTS to probe round-robin and credit exhaustion")

    # ------------------------------------------------------------------
    # Agent-scoped scenarios: Configuration (7), Delivery (3), Lost frames (4),
    # Outbox mid-batch (12), Operations (10), State (8), Streaming (9), Unknown (5)
    # ------------------------------------------------------------------
    agent_json = os.environ.get("NCP2_TEST_AGENT")
    agent_scenarios = {"delivery", "lost_frames", "unknown", "configuration", "state", "streaming", "operations", "outbox"}
    if agent_json and (wanted & agent_scenarios):
        agent = json.loads(agent_json)
        current_config: Optional[str] = None
        config_checks: List[str] = []
        config_failed: Optional[str] = None

        # Configuration catch-up at hello (with delivery credit 0 so queued work is untouched)
        if _env_flag("NCP2_TEST_DECLARATION_CONFIG") and ("configuration" in wanted or "delivery" in wanted):
            try:
                initial = hello([dict(agent, credits={"delivery": 0})])
                config = next_offer(initial["sessionId"], agent_id=agent["agentId"], kind="config.set")
                assert config is not None
                doc = config["payload"]
                if doc["kind"] != "declaration" or doc["body"] != agent["declaration"] or doc["version"] <= 0:
                    raise ValueError("Incorrect declaration catch-up")
                applied = {key: doc[key] for key in ("agentId", "kind", "version")}
                status, reply = post(
                    [dict(frame("config.applied", 2, config["seq"], applied), agentId=agent["agentId"])],
                    initial["sessionId"],
                )
                if status != 200 or reply["ack"] != 2 or any(f["type"] == "error" for f in reply["frames"]):
                    raise ValueError("Configuration application rejected")
                agent = dict(agent, config={"declaration": doc["version"]})
                current_config = "declaration"
                config_checks.append("declaration catch-up at hello and config.applied passed")
            except Exception as exc:
                config_failed = f"{type(exc).__name__}: {exc}"

        # Delivery, unreceipted replay, optional lost receipt, work frames across rejection, settle & duplicate
        need_work_flow = bool(wanted & {"delivery", "lost_frames", "configuration", "state", "streaming", "operations", "outbox"})
        session: Optional[str] = None
        offer: Optional[Dict[str, Any]] = None
        work: Optional[Dict[str, Any]] = None
        settlement: Optional[Dict[str, Any]] = None
        seq = 2

        if need_work_flow and config_failed is None:
            try:
                welcome = hello([agent])
                if not any(a["agentId"] == agent["agentId"] and a["accepted"] is True for a in welcome["agents"]):
                    raise ValueError("Fixture agent was not accepted")
                session = welcome["sessionId"]
                offer = next_offer(session, agent_id=agent["agentId"], current_config=current_config)
                assert offer is not None
                if current_config:
                    config_checks.append("unchanged declaration suppressed on reconnect")

                # Disconnect before receipting and resume from preceding event ID
                replay = next_offer(session)
                if replay != offer:
                    raise ValueError("Unreceipted SSE offer changed on resume")

                lost_receipt_verified = False
                if _env_flag("NCP2_TEST_LOST_RECEIPT"):
                    original = offer["payload"]
                    expires = datetime.datetime.fromisoformat(original["offerDeadline"].replace("Z", "+00:00"))
                    remaining = expires.timestamp() - time.time()
                    if not 0 < remaining < 120:
                        raise ValueError("Invalid fixture offer deadline")
                    while remaining > 0:
                        time.sleep(min(remaining, 20.0))
                        status, reply = post([], session)
                        if status != 200 or reply["ack"] != 1:
                            raise ValueError("Lost-receipt session expired")
                        remaining = expires.timestamp() - time.time()
                    offer = next_offer(session, offer["seq"], agent_id=agent["agentId"])
                    assert offer is not None
                    if offer["seq"] <= replay["seq"] or any(
                        offer["payload"][k] != original[k] for k in ("claimKey", "workId", "data", "digest")
                    ):
                        raise ValueError("Expired offer did not preserve its work and claim")
                    lost_receipt_verified = True

                work = offer["payload"]
                if work["permitEpoch"] != welcome["sessionEpoch"]:
                    raise ValueError("Offer belongs to another epoch")
                identity = {key: work[key] for key in ("workId", "claimKey")}

                def upstream(kind: str, frame_seq: int, payload: Dict[str, Any]) -> Dict[str, Any]:
                    assert offer is not None
                    return dict(frame(kind, frame_seq, offer["seq"], payload), agentId=agent["agentId"])

                # Valid work.receipt + unknown middle frame + valid work.start
                batch = [
                    upstream("work.receipt", 2, dict(identity, digest=work["digest"], outcome="received")),
                    upstream("conformance.unknown", 3, {}),
                    upstream("work.start", 4, identity),
                ]
                status, reply = post(batch, session)
                problems = [f["payload"] for f in reply["frames"] if f["type"] == "error"]
                if (
                    status != 200
                    or reply["ack"] != 4
                    or len(problems) != 1
                    or problems[0]["refSeq"] != 3
                    or problems[0]["code"] != "unknown_type"
                ):
                    raise ValueError("Valid work frames did not progress across rejection")
                outbox_checks.append("valid work.receipt and work.start progressed across middle unknown_type")

                settlement = dict(identity, outcome="completed", result={"text": "a<&>"})
                for s_seq, expected in ((5, "ok"), (6, "duplicate")):
                    status, reply = post([upstream("work.settle", s_seq, settlement)], session)
                    settled = [f["payload"] for f in reply["frames"] if f["type"] == "work.settled"]
                    if (
                        status != 200
                        or reply["ack"] != s_seq
                        or len(settled) != 1
                        or settled[0]["status"] != expected
                        or any(settled[0][key] != value for key, value in identity.items())
                    ):
                        raise ValueError("Invalid settlement acknowledgment")
                seq = 7

                def post_session(frames: List[Dict[str, Any]]) -> Tuple[int, Dict[str, Any]]:
                    nonlocal seq
                    st, rep = post(frames, session)
                    if st == 200 and isinstance(rep, dict) and isinstance(rep.get("ack"), int) and rep["ack"] >= seq:
                        seq = rep["ack"] + 1
                    return st, rep

                if "delivery" in wanted:
                    record(
                        "delivery",
                        "PASS",
                        "offer, unreceipted replay, receipt, start, settle ok, and duplicate settle passed",
                        ["work.offer + SSE replay", "work.receipt + work.start", "work.settle ok + duplicate"],
                    )
                if "lost_frames" in wanted:
                    if lost_receipt_verified:
                        record(
                            "lost_frames",
                            "PASS",
                            "duplicate settle resend and expired unreceipted re-offer with preserved claimKey passed",
                            ["settle resend -> duplicate", "expired unreceipted re-offer preserves claimKey"],
                        )
                    else:
                        record(
                            "lost_frames",
                            "SKIP",
                            "partial: settle resend -> duplicate passed; set NCP2_TEST_LOST_RECEIPT=1 to also probe lost receipt re-offer",
                            ["settle resend -> duplicate"],
                        )

                # --- Operations (Scenario 10) ---
                if "operations" in wanted:
                    op_checks: List[str] = []
                    try:
                        has_err_check = _env_flag("NCP2_TEST_OP_ERRORS")
                        has_write_check = bool(os.environ.get("NCP2_TEST_WRITE_OP"))
                        has_read_check = bool(os.environ.get("NCP2_TEST_READ_OP"))

                        if has_err_check:
                            op = os.environ.get("NCP2_TEST_UNAVAILABLE_READ")
                            if not op:
                                raise ValueError("NCP2_TEST_OP_ERRORS=1 requires NCP2_TEST_UNAVAILABLE_READ")
                            error_cases: List[Tuple[str, str, bool]] = [
                                (op, "unavailable", False),
                                ("conformance.undefined", "unknown_op", False),
                            ]
                            for retired_op in sorted(RETIRED_MIRROR_OPS):
                                error_cases.append((retired_op, "unavailable", True))
                            for name, expected, needs_idem in error_cases:
                                call_id = str(uuid.uuid4())
                                start_seq = seq
                                payload: Dict[str, Any] = {"op": name, "callId": call_id, "args": {}}
                                if needs_idem:
                                    payload["idempotencyKey"] = str(uuid.uuid4())
                                call = upstream("op.call", start_seq, payload)
                                status, reply = post_session([call])
                                results = [
                                    f["payload"]
                                    for f in reply["frames"]
                                    if f["type"] == "op.result" and f.get("agentId") == agent["agentId"]
                                ]
                                if (
                                    status != 200
                                    or reply["ack"] != start_seq
                                    or len(results) != 1
                                    or results[0]["callId"] != call_id
                                    or results[0]["ok"] is not False
                                    or results[0]["error"]["code"] != expected
                                    or results[0]["error"].get("retryable") is not False
                                ):
                                    raise ValueError(f"Missing or incorrect operation failure for {name}")
                            op_checks.append("unavailable (retryable=false), retired mirror-sync ops, and unknown_op error codes verified")

                        if has_write_check:
                            w_op, w_args = _parse_op_env(os.environ["NCP2_TEST_WRITE_OP"], default_op="conversation.create")
                            idem_key = str(uuid.uuid4())
                            first_result = None
                            for _ in range(2):
                                cid = str(uuid.uuid4())
                                start_seq = seq
                                call = upstream("op.call", start_seq, {"op": w_op, "callId": cid, "idempotencyKey": idem_key, "args": w_args})
                                status, reply = post_session([call])
                                results = [f["payload"] for f in reply["frames"] if f["type"] == "op.result" and f["payload"].get("callId") == cid]
                                if status != 200 or reply["ack"] != start_seq or len(results) != 1 or results[0]["ok"] is not True:
                                    raise ValueError(f"Write op {w_op} failed")
                                if first_result is None:
                                    first_result = results[0]["result"]
                                elif results[0]["result"] != first_result:
                                    raise ValueError(f"Write op {w_op} was not idempotent across retries")
                            st_lookup, rep_lookup = get_json(f"/api/v2/machine/ops/{idem_key}")
                            if st_lookup != 200 or rep_lookup.get("status") != "done" or rep_lookup.get("result") != first_result:
                                raise ValueError("Operation idempotency lookup did not return done with original result")
                            st_miss, rep_miss = get_json(f"/api/v2/machine/ops/{uuid.uuid4()}")
                            if st_miss != 200 or rep_miss.get("status") != "unknown":
                                raise ValueError("Unknown idempotency key lookup did not return unknown")
                            op_checks.append(f"write op {w_op} idempotent + /ops lookup verified")

                        if has_read_check:
                            r_op, r_args = _parse_op_env(os.environ["NCP2_TEST_READ_OP"])
                            cid = str(uuid.uuid4())
                            start_seq = seq
                            call = upstream("op.call", start_seq, {"op": r_op, "callId": cid, "args": r_args})
                            status, reply = post_session([call])
                            results = [f["payload"] for f in reply["frames"] if f["type"] == "op.result" and f["payload"].get("callId") == cid]
                            if status != 200 or reply["ack"] != start_seq or len(results) != 1 or results[0]["ok"] is not True:
                                raise ValueError(f"Read op {r_op} failed")
                            op_checks.append(f"read op {r_op} succeeded without idempotencyKey")

                        if os.environ.get("NCP2_TEST_REPORT_OP"):
                            rep_op, rep_args = _parse_op_env(os.environ["NCP2_TEST_REPORT_OP"])
                            cid = str(uuid.uuid4())
                            start_seq = seq
                            call = upstream("op.call", start_seq, {"op": rep_op, "callId": cid, "args": rep_args})
                            status, reply = post_session([call])
                            results = [f["payload"] for f in reply["frames"] if f["type"] == "op.result" and f["payload"].get("callId") == cid]
                            if status != 200 or reply["ack"] != start_seq or len(results) != 1 or results[0]["ok"] is not True:
                                raise ValueError(f"Report op {rep_op} failed")
                            # Report ops MUST reject idempotencyKey with bad_frame
                            bad_cid = str(uuid.uuid4())
                            bad_seq = seq
                            bad_call = upstream("op.call", bad_seq, {"op": rep_op, "callId": bad_cid, "idempotencyKey": str(uuid.uuid4()), "args": rep_args})
                            status_b, reply_b = post_session([bad_call])
                            errs_b = [f["payload"] for f in reply_b["frames"] if f["type"] == "error" and f["payload"].get("refSeq") == bad_seq]
                            if status_b != 200 or reply_b["ack"] != bad_seq or not errs_b or errs_b[0].get("code") != "bad_frame":
                                raise ValueError(f"Report op {rep_op} with idempotencyKey was not rejected with bad_frame")
                            op_checks.append(f"report op {rep_op} succeeded without idempotencyKey and rejected idempotencyKey")

                        if has_err_check and has_write_check and has_read_check:
                            record("operations", "PASS", "write-op idempotency, read op, unavailable, and unknown_op passed", op_checks)
                        elif op_checks:
                            missing = []
                            if not has_err_check:
                                missing.append("NCP2_TEST_OP_ERRORS=1")
                            if not has_write_check:
                                missing.append("NCP2_TEST_WRITE_OP")
                            if not has_read_check:
                                missing.append("NCP2_TEST_READ_OP")
                            record(
                                "operations",
                                "SKIP",
                                f"partial: {', '.join(op_checks)}; set {', '.join(missing)} for full live operation coverage",
                                op_checks,
                            )
                        else:
                            record(
                                "operations",
                                "SKIP",
                                "set NCP2_TEST_OP_ERRORS=1, NCP2_TEST_WRITE_OP, and NCP2_TEST_READ_OP to probe operations",
                            )
                    except Exception as exc:
                        record("operations", "FAIL", f"{type(exc).__name__}: {exc}", op_checks)

                # --- Optional mid-session config change (Scenario 7) ---
                if "configuration" in wanted and os.environ.get("NCP2_TEST_CONFIG_UPDATE_OP"):
                    try:
                        cfg_spec = json.loads(os.environ["NCP2_TEST_CONFIG_UPDATE_OP"])
                        cid = str(uuid.uuid4())
                        start_seq = seq
                        call = upstream(
                            "op.call",
                            start_seq,
                            {
                                "op": cfg_spec["op"],
                                "callId": cid,
                                "idempotencyKey": str(uuid.uuid4()),
                                "args": cfg_spec.get("args") or {},
                            },
                        )
                        status, reply = post_session([call])
                        results = [f["payload"] for f in reply["frames"] if f["type"] == "op.result" and f["payload"].get("callId") == cid]
                        if status != 200 or reply["ack"] != start_seq or len(results) != 1 or results[0]["ok"] is not True:
                            raise ValueError("Configuration update trigger op failed")
                        pushed = next_offer(session, after=offer["seq"], agent_id=agent["agentId"], kind="config.set")
                        assert pushed is not None
                        if pushed["payload"]["kind"] != cfg_spec["kind"]:
                            raise ValueError("Unexpected config.set kind on update")
                        applied_doc = {k: pushed["payload"][k] for k in ("agentId", "kind", "version")}
                        applied_seq = seq
                        status, reply = post_session([upstream("config.applied", applied_seq, applied_doc)])
                        if status != 200 or reply["ack"] != applied_seq or any(f["type"] == "error" for f in reply["frames"]):
                            raise ValueError("config.applied rejected after live change")
                        config_checks.append(f"mid-session config.set on change ({cfg_spec['kind']}) passed")
                    except Exception as exc:
                        config_failed = f"{type(exc).__name__}: {exc}"

                # --- State (Scenario 8) ---
                if "state" in wanted and _env_flag("NCP2_TEST_STATE"):
                    try:
                        conv = work.get("conversationId") or str(uuid.uuid4())
                        start_seq = seq
                        s_batch = [
                            upstream("state.set", start_seq, {"agentId": agent["agentId"], "key": "activity:" + conv, "value": {"state": "running"}, "rev": 1}),
                            upstream("state.set", start_seq + 1, {"agentId": agent["agentId"], "key": "activity:" + conv, "value": {"state": "idle"}, "rev": 2}),
                            upstream("state.clear", start_seq + 2, {"agentId": agent["agentId"], "key": "activity:" + conv}),
                        ]
                        status, reply = post_session(s_batch)
                        if status != 200 or reply["ack"] != start_seq + 2 or any(f["type"] == "error" for f in reply["frames"]):
                            raise ValueError("Live state.set / state.clear rejected")
                        record(
                            "state",
                            "PASS",
                            "live state.set monotonic rev and state.clear accepted (host-side unchanged dedup verified in --fixture)",
                            ["state.set rev 1 -> 2 accepted", "state.clear accepted"],
                        )
                    except Exception as exc:
                        record("state", "FAIL", f"{type(exc).__name__}: {exc}")

                # --- Streaming (Scenario 9) ---
                if "streaming" in wanted and _env_flag("NCP2_TEST_STREAMING"):
                    try:
                        conv = work.get("conversationId") or str(uuid.uuid4())
                        mid = make_uuid7()
                        start_seq = seq
                        final_commit = {
                            "messageId": mid,
                            "conversationId": conv,
                            "revision": 2,
                            "final": True,
                            "body": {"text": "Hello stream"},
                        }
                        st_batch = [
                            upstream("draft.delta", start_seq, {"conversationId": conv, "messageId": mid, "offset": 0, "text": "Hello "}),
                            upstream("message.commit", start_seq + 1, {"messageId": mid, "conversationId": conv, "revision": 1, "final": False, "body": {"text": "Hello "}}),
                            upstream("draft.delta", start_seq + 2, {"conversationId": conv, "messageId": mid, "offset": 6, "text": "stream"}),
                            upstream("message.commit", start_seq + 3, final_commit),
                            # Idempotent replay of final commit with same (messageId, revision)
                            upstream("message.commit", start_seq + 4, final_commit),
                        ]
                        status, reply = post_session(st_batch)
                        if status != 200 or reply["ack"] != start_seq + 4 or any(f["type"] == "error" for f in reply["frames"]):
                            raise ValueError("Live draft.delta / message.commit / idempotent retry rejected")
                        record(
                            "streaming",
                            "PASS",
                            "live draft.delta, non-final/final message.commit, and idempotent commit retry accepted (cadence timers verified in --fixture)",
                            ["draft.delta accepted", "non-final and final message.commit", "idempotent commit retry"],
                        )
                    except Exception as exc:
                        record("streaming", "FAIL", f"{type(exc).__name__}: {exc}")

                # --- Limited output profile (backward-compatible NCP2_TEST_UNSUPPORTED_OUTPUT=1) ---
                if _env_flag("NCP2_TEST_UNSUPPORTED_OUTPUT"):
                    try:
                        call_id = str(uuid.uuid4())
                        conversation = work["conversationId"]
                        start_seq = seq
                        u_batch = [
                            upstream(
                                "state.set",
                                start_seq,
                                {"agentId": agent["agentId"], "key": "activity:" + conversation, "value": {"state": "running"}, "rev": 1},
                            ),
                            upstream(
                                "draft.delta",
                                start_seq + 1,
                                {"conversationId": conversation, "messageId": "018fa123-4567-7000-8000-0123456789ab", "offset": 0, "text": "test"},
                            ),
                            upstream(
                                "op.call",
                                start_seq + 2,
                                {"op": "conversation.create", "callId": call_id, "idempotencyKey": str(uuid.uuid4()), "args": {}},
                            ),
                            upstream("work.settle", start_seq + 3, settlement),
                        ]
                        status, reply = post_session(u_batch)
                        errors = [(f["payload"]["refSeq"], f["payload"]["code"]) for f in reply["frames"] if f["type"] == "error"]
                        results = [f["payload"] for f in reply["frames"] if f["type"] == "op.result"]
                        settled = [f["payload"] for f in reply["frames"] if f["type"] == "work.settled"]
                        if (
                            status != 200
                            or reply["ack"] != start_seq + 3
                            or errors != [(start_seq, "unknown_type"), (start_seq + 1, "unknown_type")]
                            or len(results) != 1
                            or results[0]["callId"] != call_id
                            or results[0]["ok"] is not False
                            or results[0]["error"]["code"] != "unavailable"
                            or results[0]["error"]["retryable"] is not False
                            or len(settled) != 1
                            or settled[0]["status"] != "duplicate"
                        ):
                            raise ValueError("Unsupported output profile blocked a valid settlement")
                        outbox_checks.append("unsupported output profile permanent rejections did not block trailing settle")
                        if "state" in wanted and "state" not in by_slug:
                            record("state", "SKIP", "limited output profile: state.set rejected as unknown_type as expected")
                        if "streaming" in wanted and "streaming" not in by_slug:
                            record("streaming", "SKIP", "limited output profile: draft.delta rejected as unknown_type as expected")
                    except Exception as exc:
                        outbox_failed = f"{type(exc).__name__}: {exc}"
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                for slug in ("delivery", "lost_frames"):
                    if slug in wanted and slug not in by_slug:
                        record(slug, "FAIL", err_msg)
                if outbox_failed is None:
                    outbox_failed = err_msg

        # Finalize Configuration scenario (7)
        if "configuration" in wanted and "configuration" not in by_slug:
            if config_failed is not None:
                record("configuration", "FAIL", config_failed, config_checks)
            elif len(config_checks) >= 3:
                record("configuration", "PASS", "hello catch-up, unchanged suppression on reconnect, and mid-session config.set on change passed", config_checks)
            elif config_checks:
                record(
                    "configuration",
                    "SKIP",
                    f"partial: {'; '.join(config_checks)}; set NCP2_TEST_CONFIG_UPDATE_OP to also probe live mid-session config.set on change",
                    config_checks,
                )
            else:
                record("configuration", "SKIP", "set NCP2_TEST_DECLARATION_CONFIG=1 (and optionally NCP2_TEST_CONFIG_UPDATE_OP)")

        # --- Scenario 5: Unknown (interrupted delivery) ---
        if "unknown" in wanted:
            if _env_flag("NCP2_TEST_INTERRUPTED"):
                try:
                    welcome_u = hello([agent])
                    session_u = welcome_u["sessionId"]
                    offer_u = next_offer(session_u, agent_id=agent["agentId"])
                    assert offer_u is not None
                    work_u = offer_u["payload"]
                    id_u = {key: work_u[key] for key in ("workId", "claimKey")}

                    def upstream_u(kind: str, frame_seq: int, payload: Dict[str, Any]) -> Dict[str, Any]:
                        return dict(frame(kind, frame_seq, offer_u["seq"], payload), agentId=agent["agentId"])

                    status, reply = post(
                        [
                            upstream_u("work.receipt", 2, dict(id_u, digest=work_u["digest"], outcome="received")),
                            upstream_u("work.start", 3, id_u),
                        ],
                        session_u,
                    )
                    if status != 200 or reply["ack"] != 3 or any(f["type"] == "error" for f in reply["frames"]):
                        raise ValueError("Could not start interrupted delivery")
                    unsettled = dict(id_u, state="running")
                    recovered = dict(agent, unsettled=[unsettled], instanceId=str(uuid.uuid4()))
                    welcome_r = hello([recovered])
                    verdicts = [v for v in welcome_r["reconcile"] if v["claimKey"] == id_u["claimKey"]]
                    if len(verdicts) != 1 or verdicts[0]["workId"] != id_u["workId"] or verdicts[0]["verdict"] != "continue":
                        raise ValueError("Incorrect running-work reconciliation")
                    unknown_payload = dict(id_u, outcome="unknown", reason="execution_unconfirmed")
                    request = dict(frame("work.settle", 2, 1, unknown_payload), agentId=agent["agentId"])
                    status, reply = post([request], welcome_r["sessionId"])
                    if status != 200 or reply["ack"] != 2 or not any(
                        f["type"] == "work.settled"
                        and f["payload"].get("claimKey") == id_u["claimKey"]
                        and f["payload"].get("status") == "ok"
                        for f in reply["frames"]
                    ):
                        raise ValueError("Unknown settlement was not recorded")
                    recovered["unsettled"] = [dict(id_u, state="done", outcome="unknown")]
                    welcome_done = hello([recovered])
                    verdicts_done = welcome_done["reconcile"]
                    if not any(v["claimKey"] == id_u["claimKey"] and v["verdict"] == "settled" for v in verdicts_done):
                        raise ValueError("Unknown work is not terminal after reconnect")
                    # Confirm Hub does NOT automatically re-offer the unknown work item
                    reoffer_u = next_offer(
                        welcome_done["sessionId"],
                        after=1,
                        agent_id=agent["agentId"],
                        wait_timeout=min(timeout, 0.4),
                        allow_timeout=True,
                    )
                    if reoffer_u is not None and reoffer_u["payload"].get("workId") == id_u["workId"]:
                        raise ValueError("Unknown work item was automatically re-offered")
                    record(
                        "unknown",
                        "PASS",
                        "interrupted running work reconciled as continue, settled unknown, terminal on reconnect, and not automatically re-offered",
                        ["running -> reconcile continue", "settle unknown -> ok", "reconnect -> settled", "no automatic re-offer"],
                    )
                except Exception as exc:
                    record("unknown", "FAIL", f"{type(exc).__name__}: {exc}")
            else:
                record("unknown", "SKIP", "set NCP2_TEST_INTERRUPTED=1 (with a second queued delivery) to probe unknown reconciliation")

    # ------------------------------------------------------------------
    # Scenario 11: Local Transport (optional live Core socket)
    # ------------------------------------------------------------------
    if "local_transport" in wanted:
        core_sock = os.environ.get("NCP2_TEST_CORE_SOCKET")
        core_secret = os.environ.get("NCP2_TEST_CORE_SECRET")
        core_agent_raw = os.environ.get("NCP2_TEST_CONNECTOR_AGENT") or agent_json
        if core_sock and core_secret and core_agent_raw:
            try:
                lt_checks = _probe_live_local_transport(core_sock, core_secret, json.loads(core_agent_raw), timeout)
                record(
                    "local_transport",
                    "SKIP",
                    "partial: live Core secret rejection and valid handshake passed; multiplexing, ledger ownership, and drop-before-ack require controlled fault injection or --fixture",
                    lt_checks,
                )
            except Exception as exc:
                record("local_transport", "FAIL", f"{type(exc).__name__}: {exc}")
        else:
            record(
                "local_transport",
                "SKIP",
                "Hub HTTP --port does not exercise Local Transport; run --ncp2 --fixture or set NCP2_TEST_CORE_SOCKET and NCP2_TEST_CORE_SECRET",
            )

    # ------------------------------------------------------------------
    # Scenario 12: Outbox (finalize live summary)
    # ------------------------------------------------------------------
    if "outbox" in wanted and "outbox" not in by_slug:
        if outbox_failed is not None:
            record("outbox", "FAIL", outbox_failed, outbox_checks)
        else:
            record(
                "outbox",
                "SKIP",
                "partial: permanent rejection non-blocking and stale_session rejection passed; deferral (retryAfterMs) and host-side session-reset outbox replay require host peer or --fixture",
                outbox_checks,
            )

    # Fill in any remaining unselected-by-env scenarios as SKIP
    skip_hints = {
        "delivery": "set NCP2_TEST_AGENT (with a queued delivery) to probe delivery",
        "lost_frames": "set NCP2_TEST_AGENT and NCP2_TEST_LOST_RECEIPT=1 to probe lost frames",
        "unknown": "set NCP2_TEST_AGENT and NCP2_TEST_INTERRUPTED=1 to probe unknown reconciliation",
        "configuration": "set NCP2_TEST_AGENT and NCP2_TEST_DECLARATION_CONFIG=1 to probe configuration",
        "state": "set NCP2_TEST_AGENT and NCP2_TEST_STATE=1 to probe state",
        "streaming": "set NCP2_TEST_AGENT and NCP2_TEST_STREAMING=1 to probe streaming",
        "operations": "set NCP2_TEST_AGENT with NCP2_TEST_OP_ERRORS=1 / NCP2_TEST_WRITE_OP / NCP2_TEST_READ_OP",
    }
    for slug in slug_list:
        if slug not in by_slug:
            record(slug, "SKIP", skip_hints.get(slug, "live prerequisite not configured"))

    return [by_slug[slug] for slug in slug_list]


def probe(port: int, timeout: float) -> Optional[bool]:
    """Backward-compatible live probe entry point returning True when agent/credit checks ran."""
    results = run_live_conformance(port, timeout)
    failures = [r for r in results if r.status == "FAIL"]
    if failures:
        raise ValueError("; ".join(f"{r.slug}: {r.detail}" for r in failures))
    if os.environ.get("NCP2_TEST_CREDIT_AGENTS") or os.environ.get("NCP2_TEST_AGENT"):
        return True
    return None
