"""Probe an enrolled disposable Core identity on a loopback test Hub."""

import datetime
import http.client
import json
import os
import threading
import time
import uuid


def frame(kind, seq, ack, payload):
    return {"v": 2, "type": kind, "seq": seq, "ack": ack,
            "ts": time.time_ns() // 1_000_000, "payload": payload}


def probe(port, timeout):
    token = os.environ.get("NCP2_TEST_CREDENTIAL")
    host = os.environ.get("NCP2_TEST_HOST_ID")
    if not token or not host:
        raise ValueError("Provide NCP2_TEST_CREDENTIAL and NCP2_TEST_HOST_ID for an isolated peer.")

    def post(frames, session=None):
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

    def hello(agents=None):
        payload = {"hostId": host, "hostKind": "core", "hostVersion": "2.0.0",
                   "hostGeneration": str(uuid.uuid4()), "agents": agents or []}
        status, reply = post([frame("hello", 1, 0, payload)])
        if status != 200 or reply["ack"] != 1:
            raise ValueError("Handshake failed")
        welcome = reply["frames"][0]
        if welcome["type"] != "welcome" or welcome["seq"] != 1 or welcome["v"] != 2:
            raise ValueError("Expected inline welcome")
        return welcome["payload"]

    if os.environ.get("NCP2_TEST_IDLE") == "1":
        idle = hello()
        check_idle(port, token, idle["sessionId"], post)

    old = hello()
    current = hello()
    if old["sessionId"] == current["sessionId"] or old["sessionEpoch"] >= current["sessionEpoch"]:
        raise ValueError("Takeover failed")
    status, reply = post([], old["sessionId"])
    if status != 409 or reply["error"]["code"] != "stale_session":
        raise ValueError("Old keepalive accepted")
    status, reply = post([frame("conformance.unknown", i, 1, {}) for i in (2, 3)], current["sessionId"])
    if status != 200 or reply["ack"] != 3:
        raise ValueError("Batch stopped at permanent rejection")
    rejected = [f["payload"]["refSeq"] for f in reply["frames"]
                if f["type"] == "error" and f["payload"]["code"] == "unknown_type"]
    if rejected != [2, 3]:
        raise ValueError("Missing or miscorrelated permanent rejection")

    status, reply = post([frame("conformance.unknown", 2, 1, {})], old["sessionId"])
    if status != 409 or reply["error"]["code"] != "stale_session":
        raise ValueError("Old nonempty batch accepted")

    def next_offer(session, after=1, agent_id=None, kind="work.offer", current_config=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            conn.request("GET", "/api/v2/machine/stream", headers={
                "Authorization": "Bearer " + token, "X-Nilo-Session": session,
                "Last-Event-ID": str(after), "Accept": "text/event-stream"})
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError("Expected event stream")
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                line = response.readline(2**20 + 1)
                if not line or len(line) > 2**20:
                    raise ValueError("Invalid or truncated stream")
                if line.startswith(b"data:"):
                    offer = json.loads(line[5:])
                    if current_config and offer["type"] == "config.set" and offer["payload"]["kind"] == current_config:
                        raise ValueError("Current configuration replayed")
                    if offer["type"] == kind and (agent_id is None or offer["agentId"] == agent_id):
                        return offer
            raise ValueError("Missing offer")
        finally:
            conn.close()

    credit_json = os.environ.get("NCP2_TEST_CREDIT_AGENTS")
    if credit_json:
        agents = json.loads(credit_json)
        if len(agents) != 2 or any(a["credits"]["delivery"] != 2 for a in agents):
            raise ValueError("Credit fixture requires two agents with two slots each")
        ids = {a["agentId"] for a in agents}
        welcome = hello(agents)
        session = welcome["sessionId"]
        order = []
        work_ids = set()
        cursor = 1
        for _ in range(4):
            offered = next_offer(session, cursor)
            cursor = offered["seq"]
            order.append(offered["agentId"])
            work_ids.add(offered["payload"]["workId"])
        if set(order) != ids or order[:2] != order[2:] or len(work_ids) != 4:
            raise ValueError("Agents did not share offers round-robin")
        # Give only the second agent more credit. It must own the fifth offer.
        grant = dict(frame("credit.grant", 2, cursor, {"channel":"delivery","delta":1}),
                     agentId=order[1])
        status, reply = post([grant], session)
        if status != 200 or reply["ack"] != 2 or any(f["type"]=="error" for f in reply["frames"]):
            raise ValueError("Credit grant failed")
        fifth = next_offer(session, cursor)
        if fifth["agentId"] != order[1] or fifth["payload"]["workId"] in work_ids:
            raise ValueError("Exhausted credit was ignored")
        return True

    # The fixture optionally provisions one ready agent with one queued message.
    agent_json = os.environ.get("NCP2_TEST_AGENT")
    if not agent_json:
        return
    agent = json.loads(agent_json)
    current_config = None
    if os.environ.get("NCP2_TEST_DECLARATION_CONFIG") == "1":
        initial = hello([dict(agent, credits={"delivery": 0})])
        config = next_offer(initial["sessionId"], agent_id=agent["agentId"], kind="config.set")
        doc = config["payload"]
        if doc["kind"] != "declaration" or doc["body"] != agent["declaration"] or doc["version"] <= 0:
            raise ValueError("Incorrect declaration catch-up")
        applied = {key: doc[key] for key in ("agentId", "kind", "version")}
        status, reply = post([dict(frame("config.applied", 2, config["seq"], applied),
                                   agentId=agent["agentId"])], initial["sessionId"])
        if status != 200 or reply["ack"] != 2 or any(f["type"] == "error" for f in reply["frames"]):
            raise ValueError("Configuration application rejected")
        agent = dict(agent, config={"declaration": doc["version"]})
        current_config = "declaration"
    welcome = hello([agent])
    if not any(a["agentId"] == agent["agentId"] and a["accepted"] is True
               for a in welcome["agents"]):
        raise ValueError("Fixture agent was not accepted")
    session = welcome["sessionId"]
    offer = next_offer(session, agent_id=agent["agentId"], current_config=current_config)
    # Disconnect before receipting and resume from the preceding event ID.
    replay = next_offer(session)
    if replay != offer:
        raise ValueError("Unreceipted SSE offer changed on resume")
    if os.environ.get("NCP2_TEST_LOST_RECEIPT") == "1":
        original = offer["payload"]
        expires = datetime.datetime.fromisoformat(original["offerDeadline"].replace("Z", "+00:00"))
        remaining = expires.timestamp() - time.time()
        if not 0 < remaining < 120:
            raise ValueError("Invalid fixture offer deadline")
        while remaining > 0:
            time.sleep(min(remaining, 20))
            status, reply = post([], session)
            if status != 200 or reply["ack"] != 1:
                raise ValueError("Lost-receipt session expired")
            remaining = expires.timestamp() - time.time()
        offer = next_offer(session, offer["seq"])
        if (offer["seq"] <= replay["seq"] or any(
                offer["payload"][k] != original[k] for k in ("claimKey", "workId", "data", "digest"))):
            raise ValueError("Expired offer did not preserve its work and claim")
    work = offer["payload"]
    if work["permitEpoch"] != welcome["sessionEpoch"]:
        raise ValueError("Offer belongs to another epoch")
    identity = {key: work[key] for key in ("workId", "claimKey")}
    def upstream(kind, seq, payload):
        return dict(frame(kind, seq, offer["seq"], payload), agentId=agent["agentId"])

    batch = [upstream("work.receipt", 2, dict(identity, digest=work["digest"], outcome="received")),
             upstream("conformance.unknown", 3, {}),
             upstream("work.start", 4, identity)]
    status, reply = post(batch, session)
    problems = [f["payload"] for f in reply["frames"] if f["type"] == "error"]
    if (status != 200 or reply["ack"] != 4 or len(problems) != 1
            or problems[0]["refSeq"] != 3 or problems[0]["code"] != "unknown_type"):
        raise ValueError("Valid work frames did not progress across rejection")

    settlement = dict(identity, outcome="completed", result={"text": "a<&>"})
    for seq, expected in ((5, "ok"), (6, "duplicate")):
        status, reply = post([upstream("work.settle", seq, settlement)], session)
        settled = [f["payload"] for f in reply["frames"] if f["type"] == "work.settled"]
        if (status != 200 or reply["ack"] != seq or len(settled) != 1
                or settled[0]["status"] != expected
                or any(settled[0][key] != value for key, value in identity.items())):
            raise ValueError("Invalid settlement acknowledgment")
    if os.environ.get("NCP2_TEST_OP_ERRORS") == "1":
        # The fixture designates an operation unavailable in this installation.
        op = os.environ["NCP2_TEST_UNAVAILABLE_READ"]
        for seq, name, expected in ((7, op, "unavailable"), (8, "conformance.undefined", "unknown_op")):
            call_id = str(uuid.uuid4())
            call = upstream("op.call", seq, {"op": name, "callId": call_id, "args": {}})
            status, reply = post([call], session)
            results = [f["payload"] for f in reply["frames"] if f["type"] == "op.result" and f["agentId"] == agent["agentId"]]
            if (status != 200 or reply["ack"] != seq or len(results) != 1
                    or results[0]["callId"] != call_id or results[0]["ok"] is not False
                    or results[0]["error"]["code"] != expected):
                raise ValueError("Missing or incorrect operation failure")
    if os.environ.get("NCP2_TEST_UNSUPPORTED_OUTPUT") == "1":
        # Limited implementation profile. Unsupported frame kinds are
        # permanent rejections; an unsupported operation returns a result.
        seq = 9 if os.environ.get("NCP2_TEST_OP_ERRORS") == "1" else 7
        call_id = str(uuid.uuid4())
        conversation = work["conversationId"]
        batch = [
            upstream("state.set", seq, {"agentId": agent["agentId"], "key": "activity:" + conversation,
                                        "value": {"state": "running"}, "rev": 1}),
            upstream("draft.delta", seq+1, {"conversationId": conversation, "messageId": "018fa123-4567-7000-8000-0123456789ab", "offset": 0, "text": "test"}),
            upstream("op.call", seq+2, {"op": "conversation.create", "callId": call_id,
                                        "idempotencyKey": str(uuid.uuid4()), "args": {}}),
            upstream("work.settle", seq+3, settlement),
        ]
        status, reply = post(batch, session)
        errors = [(f["payload"]["refSeq"], f["payload"]["code"]) for f in reply["frames"] if f["type"] == "error"]
        results = [f["payload"] for f in reply["frames"] if f["type"] == "op.result"]
        settled = [f["payload"] for f in reply["frames"] if f["type"] == "work.settled"]
        if (status != 200 or reply["ack"] != seq+3 or errors != [(seq,"unknown_type"), (seq+1,"unknown_type")]
                or len(results) != 1 or results[0]["callId"] != call_id or results[0]["ok"] is not False
                or results[0]["error"]["code"] != "unavailable" or results[0]["error"]["retryable"] is not False
                or len(settled) != 1 or settled[0]["status"] != "duplicate"):
            raise ValueError("Unsupported output profile blocked a valid settlement")
        print("unsupported in this version: state, draft streaming, write operations; rejection semantics passed")
    if os.environ.get("NCP2_TEST_INTERRUPTED") == "1":
        # A second queued delivery runs under a new process generation.
        welcome = hello([agent])
        session = welcome["sessionId"]
        offer = next_offer(session, agent_id=agent["agentId"])
        work = offer["payload"]
        identity = {key: work[key] for key in ("workId", "claimKey")}
        status, reply = post([
            upstream("work.receipt", 2, dict(identity, digest=work["digest"], outcome="received")),
            upstream("work.start", 3, identity)], session)
        if status != 200 or reply["ack"] != 3 or any(f["type"] == "error" for f in reply["frames"]):
            raise ValueError("Could not start interrupted delivery")
        unsettled = dict(identity, state="running")
        recovered = dict(agent, unsettled=[unsettled], instanceId=str(uuid.uuid4()))
        welcome = hello([recovered])
        verdicts = [v for v in welcome["reconcile"] if v["claimKey"] == identity["claimKey"]]
        if len(verdicts) != 1 or verdicts[0]["workId"] != identity["workId"] or verdicts[0]["verdict"] != "continue":
            raise ValueError("Incorrect running-work reconciliation")
        unknown = dict(identity, outcome="unknown", reason="execution_unconfirmed")
        request = dict(frame("work.settle", 2, 1, unknown), agentId=agent["agentId"])
        status, reply = post([request], welcome["sessionId"])
        if status != 200 or reply["ack"] != 2 or not any(
                f["type"] == "work.settled" and f["payload"].get("claimKey") == identity["claimKey"]
                and f["payload"].get("status") == "ok" for f in reply["frames"]):
            raise ValueError("Unknown settlement was not recorded")
        recovered["unsettled"] = [dict(identity, state="done", outcome="unknown")]
        verdicts = hello([recovered])["reconcile"]
        if not any(v["claimKey"] == identity["claimKey"] and v["verdict"] == "settled" for v in verdicts):
            raise ValueError("Unknown work is not terminal after reconnect")
    return True

def check_idle(port, token, session, post):
    """Observe five minutes of real idle SSE and upstream keepalives."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=45)
    stopped = threading.Event()
    failures = []

    def keepalive():
        while not stopped.wait(30):
            try:
                status, reply = post([], session)
                if status != 200 or reply["ack"] != 1 or reply["frames"]:
                    raise ValueError("Unexpected idle upstream response")
            except (OSError, ValueError, KeyError, http.client.HTTPException) as error:
                failures.append(error)
                return

    thread = threading.Thread(target=keepalive)
    thread.start()
    try:
        conn.request("GET", "/api/v2/machine/stream", headers={
            "Authorization": "Bearer " + token, "X-Nilo-Session": session,
            "Last-Event-ID": "1", "Accept": "text/event-stream"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("Idle stream refused")
        start = time.monotonic()
        comments = 0
        while time.monotonic() - start < 300:
            line = response.readline(8193)
            if not line or len(line) > 8192 or (line.strip() and not line.startswith(b":")):
                raise ValueError("Non-keepalive traffic or closed idle stream")
            if line.startswith(b":"):
                comments += 1
            if failures:
                raise ValueError("Idle keepalive failed") from failures[0]
        if comments < 14:
            raise ValueError("Insufficient keepalive comments")
    finally:
        stopped.set()
        conn.close()
        thread.join()
    if failures:
        raise ValueError("Idle keepalive failed") from failures[0]
