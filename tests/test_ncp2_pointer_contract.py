# SPDX-License-Identifier: MIT
"""Contract tests for the NCP 2.0 minimal pointer and work-item boundary."""
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

import ncp
import ncp_session


def _extract_section(markdown: str, heading: str, next_heading_prefix: str) -> str:
    start = markdown.index(heading)
    rest = markdown[start + len(heading):]
    match = re.search(next_heading_prefix, rest, re.MULTILINE)
    return rest[:match.start()] if match else rest


def _extract_table_ops(section: str) -> set[str]:
    ops: set[str] = set()
    for line in section.splitlines():
        line = line.strip()
        if not line.startswith("|") or line.startswith("|---") or line.startswith("| `op`"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if not cells:
            continue
        for token in re.findall(r"`([a-z0-9_.]+)`", cells[0]):
            ops.add(token)
    return ops


class Ncp2SpecPointerContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ncp2 = (ROOT / "NCP2.md").read_text(encoding="utf-8")
        cls.spec = (ROOT / "SPEC.md").read_text(encoding="utf-8")
        cls.vectors = json.loads((ROOT / "tests/vectors/ncp2-pointer-contract.json").read_text(encoding="utf-8"))

    def test_retired_mirror_ops_removed_from_active_op_call_table(self):
        section_82 = _extract_section(self.ncp2, "### 8.2 Operations: `op.call` / `op.result`", r"^### 8\.3\b")
        active_part = section_82.split("#### Retired mirror-sync write operations", 1)[0]
        active_ops = _extract_table_ops(active_part)
        for retired in self.vectors["retiredMirrorOps"]:
            self.assertNotIn(retired, active_ops, f"{retired} must not be in the active NCP 2.0 op.call table")
        for expected_active in self.vectors["activeOps"]:
            self.assertIn(expected_active, active_ops, f"{expected_active} missing from active NCP 2.0 op.call table")

    def test_retired_mirror_ops_explicitly_rejected_as_unavailable_and_replaced_by_rpc_reads(self):
        retired_section = re.sub(r"\s+", " ", _extract_section(self.ncp2, "#### Retired mirror-sync write operations", r"^### 8\.3\b"))
        for retired in self.vectors["retiredMirrorOps"]:
            self.assertIn(f"`{retired}`", retired_section)
        self.assertIn("deprecated and removed", retired_section)
        self.assertIn('code:"unavailable"', retired_section)
        self.assertIn("retryable:false", retired_section)
        self.assertIn("section 8.3", retired_section)

        reads_section = re.sub(r"\s+", " ", _extract_section(self.ncp2, "### 8.3 Hub → host reads", r"^### 8\.4\b"))
        self.assertIn("rpc.call", reads_section)
        self.assertIn("rpc.result", reads_section)
        self.assertIn("native session", reads_section)
        self.assertIn("tool-call", reads_section)

    def test_session_missing_and_pointer_boundary_documented(self):
        section_53 = re.sub(r"\s+", " ", _extract_section(self.ncp2, "### 5.3 Frames", r"^### 5\.4\b"))
        self.assertIn("`session_missing`", section_53)
        self.assertIn('outcome:"failed", reason:"session_missing"', section_53)
        self.assertIn('outcome:"rejected", code:"session_missing"', section_53)
        self.assertIn("newSession:true", section_53)
        self.assertIn("sessionRef", section_53)
        self.assertIn("retain", section_53.lower())
        self.assertIn("silently", section_53.lower())

        section_41 = re.sub(r"\s+", " ", _extract_section(self.ncp2, "### 4.1 `hello`", r"^### 4\.2\b"))
        self.assertIn("sessionRecovery", section_41)
        self.assertIn("resumeByRef", section_41)
        self.assertIn("require_decision", section_41)
        self.assertIn("new_session_with_notice", section_41)
        self.assertIn("unsettled", section_41)
        self.assertIn("context-reset notice", section_41)

        # Cross-reference consistency with SPEC.md
        self.assertIn("sessionRecovery", self.spec)
        self.assertIn("session_missing", self.spec)
        self.assertIn("new_session_with_notice", self.spec)

    def test_write_operation_payload_fields_table_and_fixture_shapes(self):
        section_82 = _extract_section(self.ncp2, "### 8.2 Operations: `op.call` / `op.result`", r"^### 8\.3\b")
        fields_section = _extract_section(section_82, "#### Write operation payload fields", r"^#### Retired mirror-sync write operations\b")
        self.assertIn("operation_unconfirmed", fields_section)
        expected_ids = {
            "conversation.create": "conversationId",
            "message.create": "messageId",
            "message.update": "messageId",
            "question.ask": "questionId",
            "question.resolve": "questionId",
            "interaction.create": "interactionId",
            "approval.request": "approvalId",
            "notification.create": "notificationId",
            "automation.create": "automationId",
            "automation.cancel": "automationId",
            "delegation.create": "delegationId",
            "delegation.cancel": "delegationId",
            "delegation.answer": "questionId",
            "profile.update": "agentId",
            "native.created": "bindingId",
            "capability.host_key": "resourceId",
            "file.attach": "attachmentId",
        }
        documented = _extract_table_ops(fields_section)
        for op, id_field in expected_ids.items():
            self.assertIn(op, documented, f"{op} missing from NCP2.md §8.2 write payload fields table")
            self.assertIn(f"`{id_field}`", fields_section, f"{id_field} missing for {op}")

        sys.path.insert(0, str(ROOT))
        import ncp2_fixture

        hub = ncp2_fixture.ReferenceHub()
        cred = hub.register_host("fixture-tok")
        hub.register_agent(cred, "agent-1")
        sample_args = {
            "conversationId": "c1",
            "questionId": "q1",
            "messageId": "m1",
            "automationId": "a1",
            "delegationId": "d1",
            "resourceId": "r1",
            "sessionRef": "ref-1",
            "name": "file.txt",
            "size": 12,
        }
        for op, id_field in expected_ids.items():
            res = hub._execute_write_op_locked(cred, "agent-1", op, sample_args)
            self.assertIn(id_field, res, f"ReferenceHub result for {op} missing {id_field}")


def _matches_session_recovery_schema(sr_schema: dict, instance) -> bool:
    if sr_schema.get("type") == "object" and not isinstance(instance, dict):
        return False
    props = sr_schema.get("properties", {})
    if sr_schema.get("additionalProperties") is False and not set(instance) <= set(props):
        return False
    for req in sr_schema.get("required", []):
        if req not in instance:
            return False
    if "resumeByRef" in instance:
        if props["resumeByRef"].get("type") == "boolean" and not isinstance(instance["resumeByRef"], bool):
            return False
    if "onMissing" in instance:
        if instance["onMissing"] not in props["onMissing"].get("enum", []):
            return False
    cond = sr_schema.get("if", {})
    cond_val = cond.get("properties", {}).get("resumeByRef", {}).get("const")
    if "resumeByRef" in instance and instance["resumeByRef"] is cond_val:
        then_const = sr_schema.get("then", {}).get("properties", {}).get("onMissing", {}).get("const")
        if "onMissing" in instance and instance["onMissing"] != then_const:
            return False
    return True


class ManifestSchemaAndPythonContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads((ROOT / "manifest.schema.json").read_text(encoding="utf-8"))
        cls.vectors = json.loads((ROOT / "tests/vectors/ncp2-pointer-contract.json").read_text(encoding="utf-8"))

    def test_manifest_schema_session_recovery_is_optional_and_strict(self):
        self.assertNotIn("sessionRecovery", self.schema["required"])
        sr_schema = self.schema["properties"]["sessionRecovery"]
        self.assertEqual(sr_schema["type"], "object")
        self.assertIs(sr_schema["additionalProperties"], False)
        self.assertEqual(sr_schema["required"], ["resumeByRef"])
        self.assertEqual(sr_schema["properties"]["resumeByRef"]["type"], "boolean")
        self.assertEqual(sr_schema["properties"]["onMissing"]["enum"], list(ncp.SESSION_MISSING_POLICIES))
        self.assertEqual(sr_schema["if"]["properties"]["resumeByRef"]["const"], True)
        self.assertEqual(sr_schema["then"]["properties"]["onMissing"]["const"], "require_decision")

        for entry in self.vectors["validSessionRecovery"]:
            with self.subTest(valid_schema=entry["value"]):
                self.assertTrue(_matches_session_recovery_schema(sr_schema, entry["value"]))
        for bad in self.vectors["invalidSessionRecovery"]:
            with self.subTest(invalid_schema=bad):
                self.assertFalse(_matches_session_recovery_schema(sr_schema, bad))

    def test_python_sdk_matches_shared_pointer_vectors(self):
        self.assertEqual(ncp.WORK_ERROR_SESSION_MISSING, self.vectors["sessionMissingError"])
        self.assertEqual(list(ncp.NCP2_RETIRED_MIRROR_OPS), self.vectors["retiredMirrorOps"])
        for op in self.vectors["retiredMirrorOps"]:
            self.assertTrue(ncp.is_ncp2_retired_mirror_op(op))
        for op in self.vectors["activeOps"]:
            self.assertFalse(ncp.is_ncp2_retired_mirror_op(op))

        for entry in self.vectors["validSessionRecovery"]:
            with self.subTest(entry=entry):
                ncp.validate_session_recovery(entry["value"])
                self.assertEqual(
                    ncp.effective_session_missing_policy(entry["value"]),
                    entry["effectiveOnMissing"],
                )
        for bad in self.vectors["invalidSessionRecovery"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ncp.validate_session_recovery(bad)
            with self.subTest(bad_effective=bad), self.assertRaises(ValueError):
                ncp.effective_session_missing_policy(bad)

        ncp.validate_session_failure({"reason": ncp.WORK_ERROR_SESSION_MISSING})

    def test_manifest_from_backward_compat_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            for idx, manifest in enumerate(self.vectors["validManifests"]):
                path = Path(tmp) / f"valid-{idx}.json"
                path.write_text(json.dumps(manifest), encoding="utf-8")
                with self.subTest(manifest=manifest["id"]):
                    loaded = ncp_session.manifest_from(path)
                    self.assertEqual(loaded, manifest)
            for idx, manifest in enumerate(self.vectors["invalidManifests"]):
                path = Path(tmp) / f"invalid-{idx}.json"
                path.write_text(json.dumps(manifest), encoding="utf-8")
                with self.subTest(manifest=manifest["id"]), self.assertRaises(ValueError):
                    ncp_session.manifest_from(path)

        # Existing example manifest stays valid without sessionRecovery
        echo = json.loads((ROOT / "examples/echo.manifest.json").read_text(encoding="utf-8"))
        self.assertNotIn("sessionRecovery", echo)


if __name__ == "__main__":
    unittest.main()
