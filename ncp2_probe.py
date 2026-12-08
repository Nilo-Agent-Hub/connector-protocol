"""Probe an enrolled disposable Core identity on a loopback test Hub."""

import http.client
import json
import os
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

    # The fixture optionally provisions one ready agent with one queued message.
    agent_json = os.environ.get("NCP2_TEST_AGENT")
    if not agent_json:
        return
    agent = json.loads(agent_json)
    welcome = hello([agent])
    if not any(a["agentId"] == agent["agentId"] and a["accepted"] is True
               for a in welcome["agents"]):
        raise ValueError("Fixture agent was not accepted")
    session = welcome["sessionId"]
    def next_offer(session):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            conn.request("GET", "/api/v2/machine/stream", headers={
                "Authorization": "Bearer " + token, "X-Nilo-Session": session,
                "Last-Event-ID": "1", "Accept": "text/event-stream"})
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
                    if offer["type"] == "work.offer" and offer["agentId"] == agent["agentId"]:
                        return offer
            raise ValueError("Missing offer")
        finally:
            conn.close()

    offer = next_offer(session)
    # Disconnect before receipting and resume from the preceding event ID.
    replay = next_offer(session)
    if replay != offer:
        raise ValueError("Unreceipted SSE offer changed on resume")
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
    if os.environ.get("NCP2_TEST_INTERRUPTED") == "1":
        # A second queued delivery runs under a new process generation.
        welcome = hello([agent])
        session = welcome["sessionId"]
        offer = next_offer(session)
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
