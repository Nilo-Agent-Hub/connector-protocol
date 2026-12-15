# SPDX-License-Identifier: MIT
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from native_takeover import (
    CodingRegistrationRequest,
    CodingRegistrationResponse,
    ERROR_SESSION_MISSING,
    GatewayTakeoverCapabilities,
    HostTakeoverOptions,
    NativeBinding,
    NativeTakeoverState,
    disconnect_takeover_instance,
    host_apply_takeover_response,
    host_next_takeover_request,
    negotiate_native_binding_takeover,
    new_legacy_registration_request,
    new_reference_dispatch_registration_request,
    new_takeover_registration_request,
    resolve_takeover_delivery,
    validate_coding_registration_request,
    validate_coding_registration_response,
)

VECTORS_PATH = Path(__file__).resolve().parents[2] / "tests" / "vectors" / "native-binding-takeover.json"


class NativeTakeoverContractTests(unittest.TestCase):
    def setUp(self):
        self.vectors = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))

    def test_error_code_constant_matches_vectors(self):
        self.assertEqual(self.vectors["errorCodes"]["sessionMissing"], ERROR_SESSION_MISSING)

    def test_gateway_negotiation_vectors(self):
        before = copy.deepcopy(self.vectors)
        for tc in self.vectors["gatewayNegotiation"]:
            with self.subTest(id=tc["id"]):
                if tc["expectError"]:
                    with self.assertRaises(ValueError):
                        negotiate_native_binding_takeover(
                            tc["capabilities"],
                            tc["priorState"],
                            tc["request"],
                        )
                    continue
                result = negotiate_native_binding_takeover(
                    tc["capabilities"],
                    tc["priorState"],
                    tc["request"],
                )
                self.assertEqual(
                    result.response,
                    CodingRegistrationResponse.from_dict(tc["expectedResponse"]),
                )
                self.assertEqual(
                    result.state,
                    NativeTakeoverState.from_dict(tc["expectedState"]),
                )
        self.assertEqual(before, self.vectors)

    def test_host_handshake_vectors(self):
        before = copy.deepcopy(self.vectors)
        for tc in self.vectors["hostHandshake"]:
            with self.subTest(id=tc["id"]):
                state = NativeTakeoverState.from_dict(tc["initialState"])
                for idx, step in enumerate(tc["steps"]):
                    action = step["action"]
                    if action == "applyResponse":
                        if step.get("expectError"):
                            with self.assertRaises(ValueError):
                                host_apply_takeover_response(
                                    tc["host"], state, step["request"], step["response"]
                                )
                            continue
                        state = host_apply_takeover_response(
                            tc["host"], state, step["request"], step["response"]
                        )
                        self.assertEqual(
                            state,
                            NativeTakeoverState.from_dict(step["expectedState"]),
                            f"step {idx}",
                        )
                    elif action == "nextRequest":
                        if step.get("expectError"):
                            with self.assertRaises(ValueError):
                                host_next_takeover_request(tc["host"], state)
                            continue
                        decision = host_next_takeover_request(tc["host"], state)
                        self.assertEqual(decision.should_send, step["expectedShouldSend"], f"step {idx}")
                        self.assertEqual(
                            decision.request.to_dict(),
                            step["expectedRequest"],
                            f"step {idx}",
                        )
                    elif action == "disconnect":
                        state = disconnect_takeover_instance(state)
                        self.assertEqual(
                            state,
                            NativeTakeoverState.from_dict(step["expectedState"]),
                            f"step {idx}",
                        )
                    elif action == "resolveDelivery":
                        if step.get("expectError"):
                            with self.assertRaises(ValueError):
                                resolve_takeover_delivery(
                                    state, step["binding"], step.get("startNewSession", False)
                                )
                            continue
                        res = resolve_takeover_delivery(
                            state, step["binding"], step.get("startNewSession", False)
                        )
                        self.assertEqual(res.delivery.to_dict(), step["expectedDelivery"], f"step {idx}")
                        self.assertEqual(res.binding.to_dict(), step["expectedBinding"], f"step {idx}")
                    else:
                        self.fail(f"unknown action {action!r}")
        self.assertEqual(before, self.vectors)

    def test_invalid_host_response_vectors(self):
        before = copy.deepcopy(self.vectors)
        for tc in self.vectors["invalidHostResponses"]:
            with self.subTest(id=tc["id"]):
                if tc["expectError"]:
                    with self.assertRaises(ValueError):
                        host_apply_takeover_response(
                            tc["host"], tc["priorState"], tc["request"], tc["response"]
                        )
                else:
                    host_apply_takeover_response(
                        tc["host"], tc["priorState"], tc["request"], tc["response"]
                    )
        self.assertEqual(before, self.vectors)

    def test_delivery_conversion_vectors(self):
        before = copy.deepcopy(self.vectors)
        for tc in self.vectors["deliveryConversion"]:
            with self.subTest(id=tc["id"]):
                if tc["expectError"]:
                    with self.assertRaises(ValueError):
                        resolve_takeover_delivery(tc["state"], tc["binding"], tc["startNewSession"])
                    continue
                res = resolve_takeover_delivery(tc["state"], tc["binding"], tc["startNewSession"])
                self.assertEqual(res.delivery.to_dict(), tc["expectedDelivery"])
                self.assertEqual(res.binding.to_dict(), tc["expectedBinding"])
        self.assertEqual(before, self.vectors)

    def test_wire_json_shapes_and_strict_types(self):
        legacy = new_legacy_registration_request()
        self.assertTrue(legacy.is_legacy_shape())
        self.assertEqual(legacy.to_dict(), {})

        ref_no_resume = new_reference_dispatch_registration_request(False)
        self.assertEqual(ref_no_resume.to_dict(), {"dispatchByRef": True, "resumeByRef": False})

        takeover = new_takeover_registration_request()
        self.assertEqual(
            takeover.to_dict(),
            {"dispatchByRef": True, "resumeByRef": True, "takeOverNativeBindings": True},
        )

        # Reject non-boolean flags and unknown keys.
        for bad_req in (
            {"dispatchByRef": None},
            {"dispatchByRef": 1},
            {"dispatchByRef": "true"},
            {"unknownFlag": True},
            {"dispatchByRef": True, "resumeByRef": 1, "takeOverNativeBindings": True},
        ):
            with self.subTest(bad_req=bad_req), self.assertRaises(ValueError):
                validate_coding_registration_request(bad_req)

        for bad_resp in (
            {"dispatchByRef": 1},
            {"takeOverNativeBindings": True},
            {"dispatchByRef": False, "takeOverNativeBindings": True},
            {"extra": True},
        ):
            with self.subTest(bad_resp=bad_resp), self.assertRaises(ValueError):
                validate_coding_registration_response(bad_resp)

        # Reject malformed binding metadata.
        live_state = NativeTakeoverState(
            durable_takeover=True,
            reference_dispatch_active=True,
            resume_by_ref=True,
            ordinary_output=True,
        )
        for bad_binding in (
            {"bindingId": "", "topicId": "t1", "sessionRef": "s1", "status": "active", "historyCount": 1},
            {"bindingId": "b1", "topicId": "", "sessionRef": "s1", "status": "active", "historyCount": 1},
            {"bindingId": "b1", "topicId": "t1", "sessionRef": "s1", "status": "unknown", "historyCount": 1},
            {"bindingId": "b1", "topicId": "t1", "sessionRef": "s1", "status": "active", "historyCount": -1},
            {"bindingId": "b1", "topicId": "t1", "sessionRef": "s1", "status": "active", "historyCount": True},
        ):
            with self.subTest(bad_binding=bad_binding), self.assertRaises(ValueError):
                resolve_takeover_delivery(live_state, bad_binding, False)

    def test_end_to_end_gateway_and_replacement_host(self):
        caps = GatewayTakeoverCapabilities(
            supports_dispatch_by_ref=True,
            supports_native_binding_takeover=True,
        )
        opts = HostTakeoverOptions(
            wants_dispatch_by_ref=True,
            supports_resume_by_ref=True,
            requires_takeover=True,
        )

        gw_state = NativeTakeoverState()
        host_state = NativeTakeoverState()

        # Round 1
        r1 = new_legacy_registration_request()
        gw_res = negotiate_native_binding_takeover(caps, gw_state, r1)
        gw_state = gw_res.state
        host_state = host_apply_takeover_response(opts, host_state, r1, gw_res.response)

        # Round 2
        decision = host_next_takeover_request(opts, host_state)
        self.assertTrue(decision.should_send)
        gw_res = negotiate_native_binding_takeover(caps, gw_state, decision.request)
        gw_state = gw_res.state
        host_state = host_apply_takeover_response(opts, host_state, decision.request, gw_res.response)
        self.assertTrue(gw_state.durable_takeover)
        self.assertTrue(host_state.ordinary_output)

        # Convert binding on first dispatch.
        binding = NativeBinding("bind-1", "topic-1", "sess-1", "active", 12)
        deliv = resolve_takeover_delivery(gw_state, binding, False)
        self.assertTrue(deliv.delivery.marked_stale)
        self.assertEqual(deliv.binding.status, "stale")
        self.assertEqual(deliv.binding.session_ref, "sess-1")
        self.assertEqual(deliv.binding.history_count, 12)
        binding = deliv.binding

        # Disconnect + fresh replacement host instance.
        gw_state = disconnect_takeover_instance(gw_state)
        replacement_host_state = NativeTakeoverState()

        gw_res = negotiate_native_binding_takeover(caps, gw_state, new_legacy_registration_request())
        gw_state = gw_res.state
        self.assertTrue(gw_state.durable_takeover)
        self.assertFalse(gw_state.reference_dispatch_active)

        replacement_host_state = host_apply_takeover_response(
            opts, replacement_host_state, new_legacy_registration_request(), gw_res.response
        )
        decision = host_next_takeover_request(opts, replacement_host_state)
        self.assertTrue(decision.should_send)

        gw_res = negotiate_native_binding_takeover(caps, gw_state, decision.request)
        gw_state = gw_res.state
        replacement_host_state = host_apply_takeover_response(
            opts, replacement_host_state, decision.request, gw_res.response
        )
        self.assertTrue(replacement_host_state.ordinary_output)

        # Subsequent delivery keeps converted binding stale without re-migration.
        deliv = resolve_takeover_delivery(gw_state, binding, False)
        self.assertFalse(deliv.delivery.marked_stale)
        self.assertEqual(deliv.delivery.session_ref, "sess-1")
        self.assertEqual(deliv.binding.status, "stale")
        self.assertEqual(deliv.binding.history_count, 12)


if __name__ == "__main__":
    unittest.main()
