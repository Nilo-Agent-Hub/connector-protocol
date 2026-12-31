# SPDX-License-Identifier: MIT
"""Unit and integration tests for NCP 2.0 Section 11 conformance checks."""

from __future__ import annotations

import copy
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from typing import Dict, Optional
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ncp2_fixture
import ncp2_probe


class NCP2OfflineFixtureScenarioTests(unittest.TestCase):
    """Exercise each of the twelve NCP2.md section 11 scenarios individually offline."""

    def _assert_fixture_scenario_passes(self, slug: str, expected_id: int) -> ncp2_fixture.ScenarioResult:
        results = ncp2_fixture.run_fixture_conformance(selected=[slug], idle_seconds=0.25, timeout=5.0)
        self.assertEqual(len(results), 1)
        result = results[0]
        self.assertEqual(result.id, expected_id)
        self.assertEqual(result.slug, slug)
        self.assertEqual(result.mode, "fixture")
        self.assertEqual(result.status, "PASS", result.detail)
        self.assertTrue(result.checks)
        return result

    def test_01_handshake(self) -> None:
        self._assert_fixture_scenario_passes("handshake", 1)

    def test_02_idle(self) -> None:
        self._assert_fixture_scenario_passes("idle", 2)

    def test_03_delivery(self) -> None:
        self._assert_fixture_scenario_passes("delivery", 3)

    def test_04_lost_frames(self) -> None:
        self._assert_fixture_scenario_passes("lost_frames", 4)

    def test_05_unknown(self) -> None:
        self._assert_fixture_scenario_passes("unknown", 5)

    def test_06_credit(self) -> None:
        self._assert_fixture_scenario_passes("credit", 6)

    def test_07_configuration(self) -> None:
        self._assert_fixture_scenario_passes("configuration", 7)

    def test_08_state(self) -> None:
        self._assert_fixture_scenario_passes("state", 8)

    def test_09_streaming(self) -> None:
        self._assert_fixture_scenario_passes("streaming", 9)

    def test_10_operations(self) -> None:
        self._assert_fixture_scenario_passes("operations", 10)

    def test_11_local_transport(self) -> None:
        self._assert_fixture_scenario_passes("local_transport", 11)

    def test_12_outbox(self) -> None:
        self._assert_fixture_scenario_passes("outbox", 12)


class NCP2ProtocolInvariantTests(unittest.TestCase):
    """Focused boundary tests for NCP 2.0 normative requirements."""

    def test_streaming_exact_16kib_and_1s_boundaries(self) -> None:
        clock = [10.0]
        deltas = []
        commits = []
        writer = ncp2_fixture.StreamingWriter(
            str(uuid.uuid4()),
            str(uuid.uuid4()),
            deltas.append,
            commits.append,
            commit_interval_s=1.0,
            commit_bytes=16384,
            clock=lambda: clock[0],
        )
        # 16383 bytes must NOT trigger size commit
        self.assertIsNone(writer.append("a" * 16383))
        self.assertEqual(len(commits), 0)
        # 1 more byte hits 16384 -> triggers commit revision 1
        c1 = writer.append("b")
        self.assertIsNotNone(c1)
        self.assertEqual(c1["revision"], 1)
        self.assertFalse(c1["final"])

        # 0.999s elapsed with uncommitted text must NOT commit
        self.assertIsNone(writer.append("x"))
        clock[0] += 0.999
        self.assertIsNone(writer.tick())
        # Reaching 1.000s triggers time-cadence commit revision 2
        clock[0] += 0.002
        c2 = writer.tick()
        self.assertIsNotNone(c2)
        self.assertEqual(c2["revision"], 2)
        self.assertFalse(c2["final"])

        c3 = writer.finish()
        self.assertEqual(c3["revision"], 3)
        self.assertTrue(c3["final"])
        self.assertEqual(len(deltas), 3)

    def test_local_transport_drop_before_vs_after_start_ack_across_epoch_restart(self) -> None:
        hub = ncp2_fixture.ReferenceHub()
        hub.start()
        self.addCleanup(hub.close)

        tmp_root = "/tmp" if os.path.isdir("/tmp") else None
        with tempfile.TemporaryDirectory(prefix="ncp2-t-", dir=tmp_root) as tmpdir:
            os.chmod(tmpdir, 0o700)
            sock_path = os.path.join(tmpdir, "core.sock")
            secret = "secret-" + uuid.uuid4().hex
            store = ncp2_fixture.DurableHostStore()
            cred = hub.register_host()
            agent = hub.register_agent(cred)
            agent["config"] = {"declaration": 1}

            core = ncp2_fixture.LocalTransportCore(hub.port, cred, "core-1", sock_path, secret, store=store)
            core.start()
            self.addCleanup(core.close)

            conn = ncp2_fixture.LocalConnectorClient(sock_path, secret, agent)
            conn.connect()
            self.addCleanup(conn.close)

            # Item 1: dropped BEFORE work.start ack -> Core restarts (new epoch) -> hello reconcile returns permit
            item1 = hub.enqueue_work(agent["agentId"], data={"case": "drop-before-ack"})
            offer1 = conn.wait_for_frame("work.offer")
            w1 = offer1["payload"]
            conn.send_and_wait_ack(
                "work.receipt",
                {"workId": w1["workId"], "claimKey": w1["claimKey"], "digest": w1["digest"], "outcome": "received"},
            )
            core.drop_before_work_start_ack.add(w1["workId"])
            calls = []
            self.assertIsNone(conn.execute_after_start_ack(w1["workId"], w1["claimKey"], lambda: calls.append(1) or {}))
            self.assertEqual(calls, [])
            self.assertEqual(store.ledger[w1["claimKey"]]["state"], "received")

            # Simulate full Core process restart (new Hub session epoch) using same durable store
            restarted_host = ncp2_fixture.ReferenceHostClient(hub.port, cred, "core-1-restarted", store=store)
            w_restart = restarted_host.connect([agent], emit_current_state=False)
            verdicts = [v for v in w_restart["reconcile"] if v["claimKey"] == w1["claimKey"]]
            self.assertEqual(len(verdicts), 1)
            self.assertEqual(verdicts[0]["verdict"], "permit")

            # Item 2 contrast: crash AFTER Core durably records & acks work.start -> ledger is running, reconcile is continue
            core2 = ncp2_fixture.LocalTransportCore(hub.port, cred, "core-2", sock_path + ".2", secret, store=store)
            core2.start()
            self.addCleanup(core2.close)
            conn2 = ncp2_fixture.LocalConnectorClient(sock_path + ".2", secret, agent)
            conn2.connect()
            self.addCleanup(conn2.close)

            item2 = hub.enqueue_work(agent["agentId"], data={"case": "crash-after-ack"})
            offer2 = conn2.wait_for_frame("work.offer")
            w2 = offer2["payload"]
            self.assertEqual(w2["workId"], item2["workId"])
            conn2.send_and_wait_ack(
                "work.receipt",
                {"workId": w2["workId"], "claimKey": w2["claimKey"], "digest": w2["digest"], "outcome": "received"},
            )
            conn2.send_and_wait_ack("work.start", {"workId": w2["workId"], "claimKey": w2["claimKey"]})
            # Connector crashes before settling (after work.start ack)
            conn2.close()
            # The local acknowledgement precedes the upstream flush. Synchronize
            # with that frame handler before fencing its epoch on reconnect.
            with core2.lock:
                self.assertEqual(store.ledger[w2["claimKey"]]["state"], "running")
                with hub.lock:
                    self.assertEqual(hub.works[w2["workId"]]["state"], "running")

            restarted_host2 = ncp2_fixture.ReferenceHostClient(hub.port, cred, "core-2-restarted", store=store)
            w_restart2 = restarted_host2.connect([agent], emit_current_state=False)
            verdicts2 = [v for v in w_restart2["reconcile"] if v["claimKey"] == w2["claimKey"]]
            self.assertEqual(len(verdicts2), 1)
            self.assertEqual(verdicts2[0]["verdict"], "continue")


class NCP2CLIModeAndLiveProbeTests(unittest.TestCase):
    """Verify CLI flag validation, fixture mode, live mode separation, and fault detection."""

    def _run_cli(self, *args: str, env_overrides: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
        env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")}
        if env_overrides:
            env.update(env_overrides)
        return subprocess.run(
            [sys.executable, str(ROOT / "conformance.py"), *args],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )

    def test_cli_fixture_mode_full_and_json(self) -> None:
        res = self._run_cli("--ncp2", "--fixture", "--idle-seconds", "0.25")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("MODE: offline fixture", res.stdout)
        self.assertIn("SUMMARY [fixture]: 12 passed, 0 skipped, 0 failed", res.stdout)
        for num, slug, _ in ncp2_fixture.SCENARIOS:
            self.assertIn(f"PASS [fixture] {num:02d} {slug}:", res.stdout)

        res_json = self._run_cli("--ncp2", "--fixture", "--scenario", "1,6,12", "--json")
        self.assertEqual(res_json.returncode, 0, res_json.stdout + res_json.stderr)
        parsed = json.loads(res_json.stdout)
        self.assertEqual(parsed["mode"], "fixture")
        self.assertEqual(parsed["summary"], {"total": 3, "passed": 3, "skipped": 0, "failed": 0, "complete": True})
        self.assertEqual([s["slug"] for s in parsed["scenarios"]], ["handshake", "credit", "outbox"])

    def test_cli_argument_validation(self) -> None:
        for bad_args in (
            ("--ncp2",),
            ("--ncp2", "--fixture", "--port", "8080"),
            ("--fixture",),
            ("--scenario", "handshake"),
            ("--json",),
            ("--ncp2", "--fixture", "--scenario", "nonexistent"),
            ("--ncp2", "--fixture", "--idle-seconds", "0"),
        ):
            res = self._run_cli(*bad_args)
            self.assertEqual(res.returncode, 2, f"Expected argparse error for {bad_args}: {res.stdout}{res.stderr}")

    def test_live_mode_minimal_returns_incomplete_without_faking_fixture(self) -> None:
        hub = ncp2_fixture.ReferenceHub()
        port = hub.start()
        self.addCleanup(hub.close)
        cred = hub.register_host()

        res = self._run_cli(
            "--ncp2", "--port", str(port), "--json",
            env_overrides={"NCP2_TEST_CREDENTIAL": cred, "NCP2_TEST_HOST_ID": "live-min-host"},
        )
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        report = json.loads(res.stdout)
        self.assertEqual(report["mode"], "live")
        self.assertEqual(report["target"], f"127.0.0.1:{port}")
        self.assertFalse(report["summary"]["complete"])
        self.assertEqual(report["summary"]["passed"], 1)
        self.assertEqual(report["summary"]["skipped"], 11)
        self.assertEqual(report["summary"]["failed"], 0)
        by_slug = {s["slug"]: s for s in report["scenarios"]}
        self.assertEqual(by_slug["handshake"]["status"], "PASS")
        self.assertEqual(by_slug["handshake"]["mode"], "live")
        self.assertEqual(by_slug["local_transport"]["status"], "SKIP")

    def test_live_mode_full_hub_and_core_socket_coverage(self) -> None:
        hub = ncp2_fixture.ReferenceHub(
            sse_comment_interval=0.04,
            default_offer_ttl=0.25,
            unimplemented_ops={"sticker.create"},
        )
        port = hub.start()
        self.addCleanup(hub.close)

        cred = hub.register_host()
        agent = hub.register_agent(cred)
        agent["credits"] = {"delivery": 1, "control": 4, "runtime": 4, "interaction": 4}
        # Queue 2 deliveries for `agent` (1 for delivery+lost-receipt at 0 free credit, 1 for interrupted/unknown)
        hub.enqueue_work(agent["agentId"], data={"text": "first-delivery"}, offer_ttl=0.25)
        hub.enqueue_work(agent["agentId"], data={"text": "second-interrupted"}, offer_ttl=5.0)

        # Provision 2 credit agents with 3 items each
        c_agent_1 = hub.register_agent(cred)
        c_agent_2 = hub.register_agent(cred)
        for ca in (c_agent_1, c_agent_2):
            ca["config"] = {"declaration": 1}
            ca["credits"] = {"delivery": 2, "control": 4, "runtime": 4, "interaction": 4}
            for idx in range(3):
                hub.enqueue_work(ca["agentId"], data={"credit": idx}, offer_ttl=10.0)

        # Also start a live Core Local Transport socket on a separate credential so live probe doesn't take over Core
        core_cred = hub.register_host()
        core_agent = hub.register_agent(core_cred)
        tmp_root = "/tmp" if os.path.isdir("/tmp") else None
        with tempfile.TemporaryDirectory(prefix="ncp2-live-", dir=tmp_root) as tmpdir:
            os.chmod(tmpdir, 0o700)
            sock_path = os.path.join(tmpdir, "core.sock")
            core_secret = "live-core-secret-" + uuid.uuid4().hex
            core = ncp2_fixture.LocalTransportCore(hub.port, core_cred, "live-core", sock_path, core_secret)
            core.start()
            self.addCleanup(core.close)

            env = {
                "NCP2_TEST_CREDENTIAL": cred,
                "NCP2_TEST_HOST_ID": "live-full-host",
                "NCP2_TEST_IDLE": "1",
                "NCP2_TEST_CREDIT_AGENTS": json.dumps([c_agent_1, c_agent_2]),
                "NCP2_TEST_AGENT": json.dumps(agent),
                "NCP2_TEST_DECLARATION_CONFIG": "1",
                "NCP2_TEST_CONFIG_UPDATE_OP": json.dumps({
                    "op": "profile.update", "args": {"displayName": "Updated"}, "kind": "profile",
                }),
                "NCP2_TEST_LOST_RECEIPT": "1",
                "NCP2_TEST_OP_ERRORS": "1",
                "NCP2_TEST_UNAVAILABLE_READ": "sticker.create",
                "NCP2_TEST_WRITE_OP": json.dumps({"op": "conversation.create", "args": {"title": "Live"}}),
                "NCP2_TEST_READ_OP": "delegation.list",
                "NCP2_TEST_STATE": "1",
                "NCP2_TEST_STREAMING": "1",
                "NCP2_TEST_INTERRUPTED": "1",
                "NCP2_TEST_CORE_SOCKET": sock_path,
                "NCP2_TEST_CORE_SECRET": core_secret,
                "NCP2_TEST_CONNECTOR_AGENT": json.dumps(core_agent),
            }

            res = self._run_cli("--ncp2", "--port", str(port), "--idle-seconds", "0.3", "--json", env_overrides=env)
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            report = json.loads(res.stdout)
            self.assertEqual(report["mode"], "live")
            self.assertEqual(report["summary"]["failed"], 0, report)
            self.assertEqual(report["summary"]["passed"], 10, report)
            self.assertEqual(report["summary"]["skipped"], 2, report)
            by_slug = {s["slug"]: s for s in report["scenarios"]}
            for num in range(1, 11):
                slug = ncp2_fixture.SCENARIO_BY_NUM[num][1]
                self.assertEqual(by_slug[slug]["status"], "PASS", by_slug[slug])
            # Local Transport & Outbox stay SKIP with partial verified checks (honest about unverified fault/host parts)
            self.assertEqual(by_slug["local_transport"]["status"], "SKIP")
            self.assertIn("invalid local transport secret rejected", by_slug["local_transport"]["checks"])
            self.assertEqual(by_slug["outbox"]["status"], "SKIP")
            self.assertTrue(len(by_slug["outbox"]["checks"]) >= 3)

    def test_live_mode_exits_zero_when_all_selected_live_scenarios_pass(self) -> None:
        hub = ncp2_fixture.ReferenceHub()
        port = hub.start()
        self.addCleanup(hub.close)
        cred = hub.register_host()
        agent = hub.register_agent(cred)
        agent["config"] = {"declaration": 1}
        hub.enqueue_work(agent["agentId"], data={"text": "hello"})

        res = self._run_cli(
            "--ncp2", "--port", str(port), "--scenario", "1,3,8,9",
            env_overrides={
                "NCP2_TEST_CREDENTIAL": cred,
                "NCP2_TEST_HOST_ID": "selected-pass-host",
                "NCP2_TEST_AGENT": json.dumps(agent),
                "NCP2_TEST_STATE": "1",
                "NCP2_TEST_STREAMING": "1",
            },
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("SUMMARY [live]: 4 passed, 0 skipped, 0 failed", res.stdout)

    def test_live_mode_backward_compatible_limited_output_profile_and_probe_fn(self) -> None:
        hub = ncp2_fixture.ReferenceHub(
            unimplemented_ops={"delegation.list"},
            limited_output_profile=True,
        )
        port = hub.start()
        self.addCleanup(hub.close)
        cred = hub.register_host()
        agent = hub.register_agent(cred)
        agent["config"] = {"declaration": 1}
        hub.enqueue_work(agent["agentId"], data={"text": "limited"})

        env = {
            "NCP2_TEST_CREDENTIAL": cred,
            "NCP2_TEST_HOST_ID": "limited-host",
            "NCP2_TEST_AGENT": json.dumps(agent),
            "NCP2_TEST_OP_ERRORS": "1",
            "NCP2_TEST_UNAVAILABLE_READ": "delegation.list",
            "NCP2_TEST_UNSUPPORTED_OUTPUT": "1",
        }
        res = self._run_cli("--ncp2", "--port", str(port), "--json", env_overrides=env)
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        report = json.loads(res.stdout)
        self.assertEqual(report["summary"]["failed"], 0, report)
        by_slug = {s["slug"]: s for s in report["scenarios"]}
        self.assertEqual(by_slug["handshake"]["status"], "PASS")
        self.assertEqual(by_slug["delivery"]["status"], "PASS")
        self.assertIn("limited output profile", by_slug["state"]["detail"])
        self.assertIn("limited output profile", by_slug["streaming"]["detail"])

        # Direct backward-compatible ncp2_probe.probe(port, timeout) call
        hub.enqueue_work(agent["agentId"], data={"text": "direct-probe"})
        old_env = {k: os.environ.get(k) for k in env}
        try:
            os.environ.update(env)
            self.assertTrue(ncp2_probe.probe(port, 5.0))
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_live_mode_detects_nonconforming_peer_and_missing_env(self) -> None:
        # Missing credential -> exit 1
        res_missing = self._run_cli("--ncp2", "--port", "9", "--json")
        self.assertEqual(res_missing.returncode, 1)
        self.assertIn("NCP2_TEST_CREDENTIAL", res_missing.stdout)

        # Non-conforming server that fails to fence stale sessions (returns 200 instead of 409)
        epoch = [0]

        class BuggyHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or "{}")
                if self.headers.get("X-Nilo-Session") is None:
                    epoch[0] += 1
                    sid = f"sess-{epoch[0]}"
                    reply = {
                        "ack": 1,
                        "frames": [ncp2_probe.frame("welcome", 1, 1, {
                            "sessionId": sid, "sessionEpoch": epoch[0],
                            "maxFrameBytes": 1048576, "agents": [], "reconcile": [],
                        })],
                    }
                else:
                    # Bug: accepts stale session keepalives with 200 instead of 409 stale_session
                    reply = {"ack": 1, "frames": []}
                raw = json.dumps(reply).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = ThreadingHTTPServer(("127.0.0.1", 0), BuggyHandler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(timeout=2.0)))

        res_buggy = self._run_cli(
            "--ncp2", "--port", str(server.server_port), "--scenario", "1", "--json",
            env_overrides={"NCP2_TEST_CREDENTIAL": "tok", "NCP2_TEST_HOST_ID": "host"},
        )
        self.assertEqual(res_buggy.returncode, 1, res_buggy.stdout + res_buggy.stderr)
        parsed = json.loads(res_buggy.stdout)
        self.assertEqual(parsed["summary"]["failed"], 1)
        self.assertEqual(parsed["scenarios"][0]["status"], "FAIL")

    def test_live_mode_advances_seq_after_acked_scenario_failure(self) -> None:
        hub = ncp2_fixture.ReferenceHub(unimplemented_ops={"media.catalog", "conversation.create"})
        port = hub.start()
        self.addCleanup(hub.close)
        cred = hub.register_host()
        agent = hub.register_agent(cred)
        agent["config"] = {"declaration": 1}
        hub.enqueue_work(agent["agentId"], data={"text": "seq-sync"})

        res = self._run_cli(
            "--ncp2", "--port", str(port), "--scenario", "8,9,10", "--json",
            env_overrides={
                "NCP2_TEST_CREDENTIAL": cred,
                "NCP2_TEST_HOST_ID": "seq-sync-host",
                "NCP2_TEST_AGENT": json.dumps(agent),
                "NCP2_TEST_OP_ERRORS": "1",
                "NCP2_TEST_UNAVAILABLE_READ": "media.catalog",
                "NCP2_TEST_WRITE_OP": "conversation.create",
                "NCP2_TEST_STATE": "1",
                "NCP2_TEST_STREAMING": "1",
            },
        )
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        report = json.loads(res.stdout)
        by_slug = {s["slug"]: s for s in report["scenarios"]}
        self.assertEqual(by_slug["operations"]["status"], "FAIL", report)
        self.assertEqual(by_slug["state"]["status"], "PASS", report)
        self.assertEqual(by_slug["streaming"]["status"], "PASS", report)
        self.assertEqual(len(hub.messages), 1, "streaming message.commit should be evaluated, not deduplicated")

    def test_retired_mirror_ops_rejected_in_fixture_and_live_probe(self) -> None:
        hub = ncp2_fixture.ReferenceHub()
        cred = hub.register_host()
        agent = hub.register_agent(cred)
        aid = agent["agentId"]

        def send(session_header, frames):
            st, body, _headers, _drop = hub.handle_upstream_post(cred, session_header, {"frames": frames})
            self.assertEqual(st, 200, body)
            return body

        hello_reply = send(None, [ncp2_probe.frame("hello", 1, 0, {
            "hostId": "retired-ops-host",
            "hostKind": "core",
            "hostVersion": "2.0.0",
            "hostGeneration": str(uuid.uuid4()),
            "agents": [agent],
        })])
        sid = hello_reply["frames"][0]["payload"]["sessionId"]
        durable_before = hub.durable_writes

        # Missing idempotencyKey on a retired write op must be rejected with bad_frame
        bad_reply = send(sid, [dict(
            ncp2_probe.frame("op.call", 2, 1, {"callId": str(uuid.uuid4()), "op": "coding.session.upsert", "args": {}}),
            agentId=aid,
        )])
        errors = [f["payload"] for f in bad_reply["frames"] if f["type"] == "error"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["code"], "bad_frame")

        # Each retired mirror-sync op must return unavailable with retryable=false and 0 durable writes
        seq = 3
        for op_name in sorted(ncp2_fixture.RETIRED_MIRROR_OPS):
            cid = str(uuid.uuid4())
            rep = send(sid, [dict(
                ncp2_probe.frame("op.call", seq, 1, {
                    "callId": cid,
                    "op": op_name,
                    "idempotencyKey": str(uuid.uuid4()),
                    "args": {},
                }),
                agentId=aid,
            )])
            seq += 1
            results = [f["payload"] for f in rep["frames"] if f["type"] == "op.result"]
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["callId"], cid)
            self.assertIs(results[0]["ok"], False)
            self.assertEqual(results[0]["error"]["code"], "unavailable")
            self.assertIs(results[0]["error"]["retryable"], False)
        self.assertEqual(hub.durable_writes, durable_before)

        # Live probe must fail if a peer returns retryable=true for unavailable
        class RetryableUnavailableHub(ncp2_fixture.ReferenceHub):
            def _op_error(self, seq, agent_id, call_id, code, message, retryable=False):
                return super()._op_error(seq, agent_id, call_id, code, message, retryable=(code == "unavailable"))

        bad_hub = RetryableUnavailableHub(unimplemented_ops={"media.catalog"})
        bad_port = bad_hub.start()
        self.addCleanup(bad_hub.close)
        bad_cred = bad_hub.register_host()
        bad_agent = bad_hub.register_agent(bad_cred)
        bad_agent["config"] = {"declaration": 1}
        bad_hub.enqueue_work(bad_agent["agentId"], data={"text": "bad-retryable"})

        res = self._run_cli(
            "--ncp2", "--port", str(bad_port), "--scenario", "10", "--json",
            env_overrides={
                "NCP2_TEST_CREDENTIAL": bad_cred,
                "NCP2_TEST_HOST_ID": "retryable-check-host",
                "NCP2_TEST_AGENT": json.dumps(bad_agent),
                "NCP2_TEST_OP_ERRORS": "1",
                "NCP2_TEST_UNAVAILABLE_READ": "media.catalog",
            },
        )
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        report = json.loads(res.stdout)
        self.assertEqual(report["scenarios"][0]["status"], "FAIL")

    def test_undeclared_work_kinds_not_offered_and_attach_negotiates_claim_scoped_ack(self) -> None:
        hub = ncp2_fixture.ReferenceHub()
        hub.start()
        self.addCleanup(hub.close)
        cred = hub.register_host()
        agent = hub.register_agent(cred)
        agent["config"] = {"declaration": 1}
        aid = agent["agentId"]

        # Queue a control item before connecting with NO workKinds (default delivery only)
        ctrl = hub.enqueue_work(aid, kind="approval.resolve", channel="control", data={"id": str(uuid.uuid4())})
        host = ncp2_fixture.ReferenceHostClient(hub.port, cred, "work-kinds-host", timeout=5.0)
        welcome = host.connect([agent], emit_current_state=False)
        self.assertIn("op.report.v1", welcome.get("features", []))
        self.assertNotIn("workKinds", welcome["agents"][0])
        self.assertEqual(host.read_stream_frames(count=1, timeout=0.15, want_types={"work.offer"}), [])

        # Re-attach agent declaring workKinds (plus an unknown name to ignore) and claimScopedAck
        attach_agent = {
            **agent,
            "workKinds": ["approval.resolve", "unknown.future.kind"],
            "claimScopedAck": True,
        }
        host.enqueue_frame("agent.attach", attach_agent, agent_id=aid)
        _, inline = host.flush_outbox()
        attached = [f["payload"] for f in inline if f["type"] == "agent.attached"]
        self.assertEqual(len(attached), 1)
        self.assertTrue(attached[0]["accepted"])
        self.assertEqual(attached[0].get("workKinds"), ["approval.resolve"])
        self.assertIs(attached[0].get("claimScopedAck"), True)

        offers = host.read_stream_frames(count=1, timeout=2.0, want_types={"work.offer"})
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0]["payload"]["workId"], ctrl["workId"])
        self.assertEqual(offers[0]["payload"]["kind"], "approval.resolve")

    def test_upstream_json_byte_limits(self) -> None:
        hub = ncp2_fixture.ReferenceHub()
        hub.start()
        self.addCleanup(hub.close)
        cred = hub.register_host()
        agent = hub.register_agent(cred)
        agent["config"] = {"declaration": 1}
        host = ncp2_fixture.ReferenceHostClient(hub.port, cred, "wire-size")
        host.connect([agent], emit_current_state=False, rpc_methods=["directories.browse"])

        def compact(value):
            return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        # A rejected hello must not replace the session used below.
        hello = ncp2_fixture.make_frame("hello", 1, 0, {"hostId": "other", "padding": ""})
        hello["payload"]["padding"] = "x" * (1_048_577 - len(compact(hello)))
        status, reply, _ = host._raw_post([hello])
        self.assertEqual(status, 413)
        self.assertEqual(reply["error"]["code"], "too_large")

        def send(*encoded_frames):
            # Keep the exact bytes under test, including optional escapes and spaces.
            body = b' { "frames" : [ ' + b', '.join(encoded_frames) + b' ] } '
            conn = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=5)
            try:
                conn.request("POST", "/api/v2/machine/up", body, {
                    "Authorization": "Bearer " + cred, "X-Nilo-Session": host.session_id,
                    "Content-Type": "application/json",
                })
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                return json.loads(response.read())
            finally:
                conn.close()

        # Count just the result token. The same decoded value can fit or exceed
        # the bound depending on how the sender encoded it.
        limit = 262_144
        unicode_value = {"blob": "\u4e2d" * 49_000}
        exact = compact({"blob": "x" * (limit - 11)})
        for name, result, size in [
            ("utf8", compact(unicode_value), 147_011),
            ("exact", exact, limit),
            ("one over", compact({"blob": "x" * (limit - 10)}), limit + 1),
            ("internal whitespace", exact[:-1] + b" }", limit + 1),
            ("escaped", json.dumps(unicode_value, separators=(",", ":")).encode(), 294_011),
        ]:
            with self.subTest(result=name):
                self.assertEqual(len(result), size)
                answers = []
                task = threading.Thread(target=lambda: answers.append(
                    hub.call_rpc(cred, "directories.browse", {}, timeout_ms=5000)
                ), daemon=True)
                task.start()
                call = host.read_stream_frames(count=1, timeout=2, want_types={"rpc.call"})[0]
                frame = host.enqueue_frame("rpc.result", {
                    "callId": call["payload"]["callId"], "ok": True, "result": None,
                })
                raw = compact(frame).replace(b'"result":null', b'"result": ' + result + b' ')
                self.assertEqual(send(raw), {"ack": frame["seq"], "frames": []})
                host.outbox.clear()
                task.join(timeout=2)
                self.assertFalse(task.is_alive())
                if size <= limit:
                    self.assertTrue(answers[0]["ok"])
                    self.assertEqual(answers[0]["result"], json.loads(result))
                else:
                    self.assertFalse(answers[0]["ok"])
                    self.assertEqual(answers[0]["error"]["code"], "too_large")

        # Size each frame independently. An over-limit frame is acknowledged
        # with an inline rejection and the next frame still executes.
        expected_seqs = []
        for extra in (0, 1):
            with self.subTest(frame_extra=extra):
                frame = host.enqueue_frame("telemetry", {"blob": "\u4e2d" * 300_000})
                frame["payload"]["blob"] += "x" * (1_048_576 - len(compact(frame)))
                raw = compact(frame)
                raw = raw[:-1] + b" " * extra + b"}"
                self.assertEqual(len(raw), 1_048_576 + extra)
                after = host.enqueue_frame("telemetry", {"after": extra})
                reply = send(raw, compact(after))
                host.outbox.clear()
                self.assertEqual(reply["ack"], after["seq"])
                self.assertEqual(len(reply["frames"]), extra)
                if not extra:
                    expected_seqs.append(frame["seq"])
                expected_seqs.append(after["seq"])
                if extra:
                    error = reply["frames"][0]
                    self.assertEqual(error["type"], "error")
                    self.assertEqual(error["payload"]["code"], "too_large")
                    self.assertEqual(error["payload"]["refSeq"], frame["seq"])
        self.assertEqual([f["seq"] for f in hub.telemetry_frames], expected_seqs)

    def test_rpc_call_limits_late_result_and_disconnect_unavailable(self) -> None:
        hub = ncp2_fixture.ReferenceHub()
        hub.start()
        self.addCleanup(hub.close)
        cred = hub.register_host()
        agent = hub.register_agent(cred)
        agent["config"] = {"declaration": 1}
        aid = agent["agentId"]
        host = ncp2_fixture.ReferenceHostClient(hub.port, cred, "rpc-host", timeout=5.0)
        host.connect([agent], emit_current_state=False, rpc_methods=["directories.browse"])

        # 1. Undeclared method fails locally without emitting rpc.call
        undec = hub.call_rpc(cred, "unknown.method", {}, timeout_ms=200)
        self.assertIs(undec["ok"], False)
        self.assertEqual(undec["error"]["code"], "unavailable")

        # 2. Both errors complete a call without ending the session.
        for expected, response in [
            ("denied", {"ok": False, "error": {"code": "denied"}}),
            ("too_large", {"ok": True, "result": {"blob": "x" * (ncp2_fixture.RPC_MAX_RESULT_BYTES + 64)}}),
        ]:
            answers = []
            task = threading.Thread(
                target=lambda: answers.append(hub.call_rpc(cred, "directories.browse", {}, timeout_ms=5000)),
                daemon=True,
            )
            task.start()
            call = host.read_stream_frames(count=1, timeout=2.0, want_types={"rpc.call"})[0]
            host.enqueue_frame("rpc.result", {"callId": call["payload"]["callId"], **response})
            self.assertEqual(host.flush_outbox(), (200, []))
            task.join(timeout=2.0)
            self.assertFalse(task.is_alive())
            self.assertFalse(answers[0]["ok"])
            self.assertEqual(answers[0]["error"]["code"], expected)

        # 3. Timeout followed by late rpc.result: late result is silently discarded (no error frame)
        to_res = hub.call_rpc(cred, "directories.browse", {"directoryId": "slow"}, timeout_ms=40)
        self.assertIs(to_res["ok"], False)
        self.assertEqual(to_res["error"]["code"], "timeout")
        late_frame = host.read_stream_frames(count=1, timeout=2.0, want_types={"rpc.call"})[0]
        errs_before = len(host.permanent_rejections)
        host.enqueue_frame("rpc.result", {"callId": late_frame["payload"]["callId"], "ok": True, "result": {"late": True}})
        host.flush_outbox()
        self.assertEqual(len(host.permanent_rejections), errs_before)

        # 4. Agent detach fails agent-scoped in-flight RPC with unavailable
        detach_box = []
        t_det = threading.Thread(
            target=lambda: detach_box.append(
                hub.call_rpc(cred, "directories.browse", {"directoryId": "agent-scoped"}, agent_id=aid, timeout_ms=2000)
            ),
            daemon=True,
        )
        t_det.start()
        _ = host.read_stream_frames(count=1, timeout=2.0, want_types={"rpc.call"})[0]
        host.enqueue_frame("agent.detach", {"agentId": aid}, agent_id=aid)
        host.flush_outbox()
        t_det.join(timeout=2.0)
        self.assertEqual(detach_box[0]["ok"], False)
        self.assertEqual(detach_box[0]["error"]["code"], "unavailable")

        # 5. Concurrency limit (16) rejects the 17th concurrent call with unavailable; takeover fails all 16
        threads = []
        results = []
        for idx in range(ncp2_fixture.RPC_MAX_CONCURRENT):
            th = threading.Thread(
                target=lambda i=idx: results.append(hub.call_rpc(cred, "directories.browse", {"i": i}, timeout_ms=2000)),
                daemon=True,
            )
            th.start()
            threads.append(th)
        got = host.read_stream_frames(count=ncp2_fixture.RPC_MAX_CONCURRENT, timeout=2.0, want_types={"rpc.call"})
        self.assertEqual(len(got), ncp2_fixture.RPC_MAX_CONCURRENT)
        overflow = hub.call_rpc(cred, "directories.browse", {"i": 99}, timeout_ms=500)
        self.assertIs(overflow["ok"], False)
        self.assertEqual(overflow["error"]["code"], "unavailable")

        # Session takeover immediately fails all 16 waiting RPCs with unavailable
        host2 = ncp2_fixture.ReferenceHostClient(hub.port, cred, "rpc-host-takeover", timeout=5.0)
        host2.connect([agent], emit_current_state=False, rpc_methods=["directories.browse"])
        for th in threads:
            th.join(timeout=2.0)
        self.assertEqual(len(results), ncp2_fixture.RPC_MAX_CONCURRENT)
        for r in results:
            self.assertIs(r["ok"], False)
            self.assertEqual(r["error"]["code"], "unavailable")

    def test_live_probe_report_op_and_idempotency_key_rejection(self) -> None:
        hub = ncp2_fixture.ReferenceHub()
        port = hub.start()
        self.addCleanup(hub.close)
        cred = hub.register_host()
        agent = hub.register_agent(cred)
        agent["config"] = {"declaration": 1}
        hub.enqueue_work(agent["agentId"], data={"text": "report-probe"})

        res = self._run_cli(
            "--ncp2", "--port", str(port), "--scenario", "10", "--json",
            env_overrides={
                "NCP2_TEST_CREDENTIAL": cred,
                "NCP2_TEST_HOST_ID": "report-probe-host",
                "NCP2_TEST_AGENT": json.dumps(agent),
                "NCP2_TEST_OP_ERRORS": "1",
                "NCP2_TEST_UNAVAILABLE_READ": "sticker.create",
                "NCP2_TEST_WRITE_OP": json.dumps({"op": "conversation.create", "args": {"title": "Live"}}),
                "NCP2_TEST_READ_OP": "capability.list",
                "NCP2_TEST_REPORT_OP": json.dumps({"op": "coding.connect", "args": {"instanceId": str(uuid.uuid4())}}),
            },
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        report = json.loads(res.stdout)
        self.assertEqual(report["scenarios"][0]["status"], "PASS", report)
        self.assertTrue(any("report op coding.connect" in c for c in report["scenarios"][0]["checks"]))


if __name__ == "__main__":
    unittest.main()
