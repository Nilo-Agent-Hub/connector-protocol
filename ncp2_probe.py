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

    def hello():
        payload = {"hostId": host, "hostKind": "core", "hostVersion": "2.0.0",
                   "hostGeneration": str(uuid.uuid4()), "agents": []}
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
