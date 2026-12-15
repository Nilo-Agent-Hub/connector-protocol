# SPDX-License-Identifier: MIT
from __future__ import annotations

import copy
import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = ROOT / "SPEC.md"
VECTORS_PATH = ROOT / "tests" / "vectors" / "native-binding-takeover.json"

sys.path.insert(0, str(ROOT / "python"))
from native_takeover import (  # noqa: E402
    CodingRegistrationResponse,
    ERROR_SESSION_MISSING,
    NativeTakeoverState,
    disconnect_takeover_instance,
    host_apply_takeover_response,
    host_next_takeover_request,
    negotiate_native_binding_takeover,
    resolve_takeover_delivery,
)


def extract_reference_dispatch_section(spec_text: str) -> str:
    match = re.search(
        r"^#### Reference dispatch\s*\n(.*?)(?=^#### |\Z)",
        spec_text,
        flags=re.MULTILINE | re.DOTALL,
    )
    if not match:
        raise AssertionError("SPEC.md is missing the '#### Reference dispatch' section")
    return match.group(1)


class NativeBindingTakeoverSpecAndVectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec_text = SPEC_PATH.read_text(encoding="utf-8")
        cls.ref_section = extract_reference_dispatch_section(cls.spec_text)
        cls.vectors = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))

    def test_spec_normative_keywords_present(self):
        normalized = re.sub(r"\s+", " ", self.ref_section)
        required_terms = [
            "offersDispatchByRef:true",
            "offersNativeBindingTakeover:true",
            "dispatchByRef:true",
            "resumeByRef:true",
            "takeOverNativeBindings:true",
            "legacy registration shape",
            "ordinary output",
            "durable for the host across disconnect, standby and instance replacement",
            "does not reclassify its topics",
            "live negotiated reference-dispatch instance",
            "marks the binding stale atomically",
            "Converted bindings remain inactive",
            "Existing history and revoked bindings",
            "sessionRef",
            "session_missing",
            "newSession:true",
        ]
        for term in required_terms:
            with self.subTest(term=term):
                self.assertIn(term, normalized)

    def test_vector_file_integrity_and_unique_ids(self):
        self.assertEqual(self.vectors["schemaVersion"], 1)
        self.assertEqual(self.vectors["specSection"], "Reference dispatch")
        self.assertEqual(self.vectors["errorCodes"]["sessionMissing"], ERROR_SESSION_MISSING)

        sections = (
            "gatewayNegotiation",
            "hostHandshake",
            "invalidHostResponses",
            "deliveryConversion",
        )
        for section in sections:
            items = self.vectors.get(section)
            self.assertIsInstance(items, list, f"{section} must be a list")
            self.assertGreater(len(items), 0, f"{section} must not be empty")
            seen: set[str] = set()
            for item in items:
                item_id = item.get("id")
                self.assertIsInstance(item_id, str)
                self.assertTrue(item_id.strip(), f"{section} contains blank id")
                self.assertNotIn(item_id, seen, f"duplicate id {item_id!r} in {section}")
                seen.add(item_id)
                self.assertIsInstance(item.get("description"), str)
                self.assertTrue(item["description"].strip(), f"{item_id} missing description")

    def test_vector_matrix_covers_all_required_scenarios(self):
        gw_cases = self.vectors["gatewayNegotiation"]
        # 1. Gateway does not offer offersNativeBindingTakeover (dispatch-only and neither).
        self.assertTrue(
            any(
                c["capabilities"]["supportsDispatchByRef"]
                and not c["capabilities"]["supportsNativeBindingTakeover"]
                and c["request"].get("takeOverNativeBindings") is True
                and not c["expectError"]
                and not c["expectedState"]["durableTakeover"]
                for c in gw_cases
            )
        )
        self.assertTrue(
            any(
                not c["capabilities"]["supportsDispatchByRef"]
                and not c["capabilities"]["supportsNativeBindingTakeover"]
                and c["request"].get("takeOverNativeBindings") is True
                and not c["expectError"]
                and not c["expectedState"]["durableTakeover"]
                for c in gw_cases
            )
        )
        # 2. Takeover request missing dispatchByRef:true or resumeByRef:true is rejected.
        self.assertTrue(
            any(
                c["request"].get("takeOverNativeBindings") is True
                and c["request"].get("dispatchByRef") is not True
                and c["expectError"]
                for c in gw_cases
            )
        )
        self.assertTrue(
            any(
                c["request"].get("takeOverNativeBindings") is True
                and c["request"].get("dispatchByRef") is True
                and c["request"].get("resumeByRef") is not True
                and c["expectError"]
                for c in gw_cases
            )
        )
        # 3. Full two-step takeover handshake + ack of both flags.
        self.assertTrue(
            any(
                c["host"]["requiresTakeover"]
                and any(
                    s["action"] == "applyResponse"
                    and s["response"].get("dispatchByRef") is True
                    and s["response"].get("takeOverNativeBindings") is True
                    and s["expectedState"]["ordinaryOutput"] is True
                    for s in c["steps"]
                )
                for c in self.vectors["hostHandshake"]
            )
        )
        # 4. Durability across standby/disconnect and reconnect without full re-migration.
        self.assertTrue(
            any(
                any(s["action"] == "disconnect" and s["expectedState"]["durableTakeover"] for s in c["steps"])
                and any(
                    s["action"] == "resolveDelivery"
                    and not s.get("expectError")
                    and s["binding"]["status"] == "stale"
                    and s["expectedDelivery"]["markedStale"] is False
                    for s in c["steps"]
                )
                for c in self.vectors["hostHandshake"]
            )
        )
        # 5. Reference-only host (takeOverNativeBindings:false / omitted) and legacy host unaffected.
        self.assertTrue(
            any(
                c["request"].get("dispatchByRef") is True
                and c["request"].get("resumeByRef") is True
                and c["request"].get("takeOverNativeBindings") is False
                and not c["expectError"]
                and c["expectedState"]["referenceDispatchActive"] is True
                and c["expectedState"]["durableTakeover"] is False
                for c in gw_cases
            )
        )
        self.assertTrue(
            any(
                c["request"] == {}
                and not c["expectError"]
                and c["expectedState"]["referenceDispatchActive"] is False
                and c["expectedState"]["durableTakeover"] is False
                for c in gw_cases
            )
        )
        # 6. Gateway response with takeOverNativeBindings:true and dispatchByRef:false/omitted rejected.
        self.assertTrue(
            any(
                c["response"].get("takeOverNativeBindings") is True
                and c["response"].get("dispatchByRef") is not True
                and c["expectError"]
                for c in self.vectors["invalidHostResponses"]
            )
        )
        # 7. Atomic active -> stale binding conversion and revoked binding preservation.
        self.assertTrue(
            any(
                c["binding"]["status"] == "active"
                and not c["expectError"]
                and c["expectedDelivery"]["markedStale"] is True
                and c["expectedBinding"]["status"] == "stale"
                and c["expectedBinding"]["sessionRef"] == c["binding"]["sessionRef"]
                and c["expectedBinding"]["historyCount"] == c["binding"]["historyCount"]
                for c in self.vectors["deliveryConversion"]
            )
        )
        self.assertTrue(
            any(
                c["binding"]["status"] == "revoked" and c["expectError"]
                for c in self.vectors["deliveryConversion"]
            )
        )

    def test_execute_all_shared_vectors_without_mutation(self):
        snapshot = copy.deepcopy(self.vectors)

        for tc in self.vectors["gatewayNegotiation"]:
            with self.subTest(gateway=tc["id"]):
                if tc["expectError"]:
                    with self.assertRaises(ValueError):
                        negotiate_native_binding_takeover(tc["capabilities"], tc["priorState"], tc["request"])
                else:
                    res = negotiate_native_binding_takeover(tc["capabilities"], tc["priorState"], tc["request"])
                    self.assertEqual(res.response, CodingRegistrationResponse.from_dict(tc["expectedResponse"]))
                    self.assertEqual(res.state, NativeTakeoverState.from_dict(tc["expectedState"]))

        for tc in self.vectors["hostHandshake"]:
            with self.subTest(handshake=tc["id"]):
                state = NativeTakeoverState.from_dict(tc["initialState"])
                for step in tc["steps"]:
                    action = step["action"]
                    if action == "applyResponse":
                        state = host_apply_takeover_response(tc["host"], state, step["request"], step["response"])
                        self.assertEqual(state, NativeTakeoverState.from_dict(step["expectedState"]))
                    elif action == "nextRequest":
                        decision = host_next_takeover_request(tc["host"], state)
                        self.assertEqual(decision.should_send, step["expectedShouldSend"])
                        self.assertEqual(decision.request.to_dict(), step["expectedRequest"])
                    elif action == "disconnect":
                        state = disconnect_takeover_instance(state)
                        self.assertEqual(state, NativeTakeoverState.from_dict(step["expectedState"]))
                    elif action == "resolveDelivery":
                        if step.get("expectError"):
                            with self.assertRaises(ValueError):
                                resolve_takeover_delivery(state, step["binding"], step.get("startNewSession", False))
                        else:
                            res = resolve_takeover_delivery(state, step["binding"], step.get("startNewSession", False))
                            self.assertEqual(res.delivery.to_dict(), step["expectedDelivery"])
                            self.assertEqual(res.binding.to_dict(), step["expectedBinding"])

        for tc in self.vectors["invalidHostResponses"]:
            with self.subTest(invalid_response=tc["id"]):
                with self.assertRaises(ValueError):
                    host_apply_takeover_response(tc["host"], tc["priorState"], tc["request"], tc["response"])

        for tc in self.vectors["deliveryConversion"]:
            with self.subTest(delivery=tc["id"]):
                if tc["expectError"]:
                    with self.assertRaises(ValueError):
                        resolve_takeover_delivery(tc["state"], tc["binding"], tc["startNewSession"])
                else:
                    res = resolve_takeover_delivery(tc["state"], tc["binding"], tc["startNewSession"])
                    self.assertEqual(res.delivery.to_dict(), tc["expectedDelivery"])
                    self.assertEqual(res.binding.to_dict(), tc["expectedBinding"])

        self.assertEqual(snapshot, self.vectors)


if __name__ == "__main__":
    unittest.main()
