#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Check the reference SDK or a local Connector's basic NCP wire lifecycle.

This command executes --executable with current-user permissions. It is not a
sandbox, publisher certification or an arbitrary-code safety check.
"""
import argparse
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
import uuid


def executable_check(executable: Path, manifest: dict, timeout: float) -> bool:
    token, agent_id, instance_id = "fixture-" + uuid.uuid4().hex, str(uuid.uuid4()), str(uuid.uuid4())
    conversation_id, delivery_id = str(uuid.uuid4()), str(uuid.uuid4())
    delivery = {"id": delivery_id, "conversation": {"id": conversation_id},
                "message": {"id": str(uuid.uuid4()), "role": "user", "text": "NCP conformance probe"}, "history": []}
    acknowledged = threading.Event()
    messages, problems = {}, []
    handshaken = False

    def session_response():
        expires = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=90)
        return {"protocol": manifest["protocol"], "agentId": agent_id, "instanceId": instance_id,
                "connector": manifest, "heartbeatIntervalSeconds": 30,
                "leaseExpiresAt": expires.isoformat().replace("+00:00", "Z")}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.handle_api()

        def do_POST(self):
            self.handle_api()

        def handle_api(self):
            nonlocal handshaken
            try:
                assert self.headers.get("Authorization") == "Bearer " + token, "missing scoped credential"
                length = int(self.headers.get("Content-Length", "0"))
                assert 0 <= length <= 131072, "oversized body"
                body = json.loads(self.rfile.read(length) or "{}")
                path = urlsplit(self.path).path
                result = {}
                status = 200
                if self.command == "POST" and path == "/api/connector/handshake":
                    assert body == {"connector": manifest, "instanceId": instance_id}, "handshake declaration mismatch"
                    handshaken = True
                    result = session_response()
                else:
                    assert handshaken, "request before handshake"
                    assert self.headers.get("X-Nilo-Connector-Instance") == instance_id, "missing instance fence"
                    if self.command == "GET" and path == "/api/connector/inbox":
                        result = {"deliveries": [] if acknowledged.is_set() else [delivery]}
                        if acknowledged.is_set():
                            time.sleep(0.05)
                    elif self.command == "POST" and path == "/api/connector/conversations/" + conversation_id + "/messages":
                        key = str(uuid.UUID(body["clientMessageId"]))
                        assert isinstance(body.get("text"), str) and body["text"].strip(), "missing text reply"
                        assert set(body) <= {"text", "clientMessageId", "streaming"}, "unsupported message extension"
                        previous = messages.get(key)
                        assert previous is None or previous["text"] == body["text"], "idempotency key changed content"
                        result = messages.setdefault(key, {"id": str(uuid.uuid4()), "text": body["text"]})
                        status = 201
                    elif self.command == "POST" and path == "/api/connector/deliveries/" + delivery_id + "/ack":
                        assert body.get("ok") is True, "probe was not acknowledged successfully"
                        assert len(messages) == 1, "expected one reply before ACK"
                        status = 204
                        acknowledged.set()
                    elif self.command == "POST" and path == "/api/connector/heartbeat":
                        result = session_response()
                    elif self.command == "POST" and path == "/api/connector/disconnect":
                        status = 204
                    else:
                        raise AssertionError("unsupported request")
            except (AssertionError, KeyError, ValueError, TypeError) as error:
                problems.append(type(error).__name__)
                status, result = 400, {"error": "validation_error"}
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                if status != 204:
                    self.wfile.write(json.dumps(result).encode())
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with tempfile.TemporaryDirectory(prefix="ncp-conformance-") as temporary:
            os.chmod(temporary, 0o700)
            bootstrap = {"protocol": "nilo-connector-bootstrap", "version": 1,
                         "hubUrl": "http://127.0.0.1:" + str(server.server_port), "token": token,
                         "instanceId": instance_id, "agentId": agent_id, "connectorId": manifest["id"],
                         "manifest": manifest, "stateDir": temporary}
            with tempfile.TemporaryFile() as output:
                process = subprocess.Popen([str(executable)], cwd=temporary, stdin=subprocess.PIPE, stdout=output, stderr=output,
                                           env={"PATH": os.environ.get("PATH", ""), "HOME": temporary, "TMPDIR": temporary})
                try:
                    process.stdin.write((json.dumps(bootstrap) + "\n").encode())
                    process.stdin.close()
                    deadline = time.monotonic() + timeout
                    while time.monotonic() < deadline and process.poll() is None and not acknowledged.wait(0.05):
                        pass
                finally:
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
                output.seek(0)
                if token.encode() in output.read():
                    problems.append("credential_in_output")
    finally:
        server.shutdown()
        server.server_close()
        worker.join()
    if problems or not acknowledged.is_set():
        print("FAIL: executable did not complete a valid handshake, delivery, reply and ACK, or exposed the fixture credential.", file=sys.stderr)
        return False
    print("PASS: executable handshake, scoped HTTP requests, one reply and ACK; fixture credential absent from output.")
    return True


import http.client


def _emit_ncp2_report(mode: str, target: str, results, as_json: bool) -> int:
    passed = sum(1 for r in results if r.status == "PASS")
    skipped = sum(1 for r in results if r.status == "SKIP")
    failed = sum(1 for r in results if r.status == "FAIL")
    total = len(results)
    complete = failed == 0 and skipped == 0

    if mode == "fixture":
        note = "Offline fixture results exercise the built-in reference peers and do not verify an external implementation."
    else:
        note = "Live results reflect checks actually executed against the target peer; skipped scenarios were not verified."

    if as_json:
        report = {
            "mode": mode,
            "target": target,
            "note": note,
            "summary": {
                "total": total,
                "passed": passed,
                "skipped": skipped,
                "failed": failed,
                "complete": complete,
            },
            "scenarios": [r.to_dict() for r in results],
        }
        print(json.dumps(report, indent=2))
    else:
        if mode == "fixture":
            print("MODE: offline fixture (self-contained reference Hub/Core/Connector; not an external implementation)")
        else:
            print(f"MODE: live peer ({target})")
        for r in results:
            print(f"{r.status:4s} [{r.mode}] {r.id:02d} {r.slug}: {r.detail}")
        if mode == "fixture":
            print(f"SUMMARY [fixture]: {passed} passed, {skipped} skipped, {failed} failed (offline fixture only; external implementation not verified)")
        else:
            print(f"SUMMARY [live]: {passed} passed, {skipped} skipped, {failed} failed")

    if failed > 0:
        if not as_json:
            print(f"FAIL [{mode}]: {failed} of {total} NCP 2 section 11 scenarios failed.", file=sys.stderr)
        return 1
    if skipped > 0:
        if not as_json:
            print(f"INCOMPLETE [{mode}]: {skipped} of {total} NCP 2 section 11 scenarios skipped; remaining peer checks were not exercised.", file=sys.stderr)
        return 2
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", type=Path, help="run this trusted local executable against a temporary Hub fixture")
    parser.add_argument("--manifest", type=Path, help="the executable's public manifest")
    parser.add_argument("--timeout", type=float, default=10, help="maximum seconds for the executable or peer to answer")
    parser.add_argument("--ncp2", action="store_true", help="run NCP 2.0 section 11 conformance checks")
    parser.add_argument("--fixture", action="store_true", help="run offline NCP 2.0 section 11 checks against the built-in reference fixture")
    parser.add_argument("--port", type=int, help="loopback port of an isolated live NCP 2.0 peer")
    parser.add_argument("--scenario", action="append", help="filter NCP 2.0 scenarios by number (1-12) or name (repeatable or comma-separated)")
    parser.add_argument("--idle-seconds", type=float, help="override idle window seconds for scenario 2 (default 0.35 for --fixture, 300 for live --port)")
    parser.add_argument("--json", action="store_true", dest="as_json", help="emit machine-readable JSON output for --ncp2")
    args = parser.parse_args()
    if (args.executable is None) != (args.manifest is None):
        parser.error("--executable and --manifest must be supplied together")
    if not 1 <= args.timeout <= 120:
        parser.error("--timeout must be between 1 and 120 seconds")
    if args.idle_seconds is not None and args.idle_seconds <= 0:
        parser.error("--idle-seconds must be positive")
    if args.ncp2:
        if args.executable:
            parser.error("--ncp2 cannot be combined with --executable")
        if args.fixture and args.port is not None:
            parser.error("--fixture and --port are mutually exclusive")
        if not args.fixture and (args.port is None or not 1 <= args.port <= 65535):
            parser.error("--ncp2 requires either --fixture or a valid loopback --port (1-65535)")
        from ncp2_fixture import parse_scenario_selection, run_fixture_conformance
        try:
            selected = parse_scenario_selection(args.scenario)
        except ValueError as error:
            parser.error(str(error))
        if args.fixture:
            idle_s = args.idle_seconds if args.idle_seconds is not None else 0.35
            results = run_fixture_conformance(selected=selected, idle_seconds=idle_s, timeout=args.timeout)
            return _emit_ncp2_report("fixture", "offline-reference-fixture", results, args.as_json)
        from ncp2_probe import run_live_conformance
        try:
            results = run_live_conformance(args.port, args.timeout, selected=selected, idle_seconds=args.idle_seconds)
        except (OSError, ValueError, KeyError, TypeError, IndexError, http.client.HTTPException) as error:
            if args.as_json:
                print(json.dumps({
                    "mode": "live",
                    "target": f"127.0.0.1:{args.port}",
                    "error": f"{type(error).__name__}: {error}",
                    "summary": {"total": 0, "passed": 0, "skipped": 0, "failed": 1, "complete": False},
                    "scenarios": [],
                }, indent=2))
            else:
                print(f"FAIL [live]: {error}", file=sys.stderr)
            return 1
        return _emit_ncp2_report("live", f"127.0.0.1:{args.port}", results, args.as_json)
    if args.port is not None:
        parser.error("--port requires --ncp2")
    if args.fixture:
        parser.error("--fixture requires --ncp2")
    if args.scenario:
        parser.error("--scenario requires --ncp2")
    if args.idle_seconds is not None:
        parser.error("--idle-seconds requires --ncp2")
    if args.as_json:
        parser.error("--json requires --ncp2")
    if args.executable is None:
        suite = unittest.defaultTestLoader.discover(str(Path(__file__).resolve().parent / "tests"), pattern="test_*.py")
        return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1
    try:
        manifest = json.loads(args.manifest.read_text())
        return 0 if executable_check(args.executable.resolve(strict=True), manifest, args.timeout) else 1
    except (OSError, ValueError, KeyError, TypeError):
        print("FAIL: could not load manifest or execute Connector.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
