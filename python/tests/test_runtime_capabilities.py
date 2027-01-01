import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ncp import (
    effective_session_missing_policy,
    is_ncp2_retired_mirror_op,
    validate_generic_runtime_capabilities,
    validate_runtime_capabilities,
    validate_session_recovery,
)


class RuntimeCapabilityBoundaryTests(unittest.TestCase):
    def test_generic_extensions_follow_shared_vectors(self):
        vectors = json.loads((Path(__file__).resolve().parents[2] / "tests/vectors/runtime-capabilities.json").read_text())
        for value in vectors["valid"]:
            with self.subTest(value=value):
                validate_generic_runtime_capabilities({key: item for key, item in value.items() if key != "nativeSettings"})
                validate_runtime_capabilities(value)
        for value in vectors["invalid"]:
            if "nativeSettings" in value:
                continue
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_generic_runtime_capabilities(value)

    def test_native_contract_boundary_remains_closed(self):
        for native in ["codex", "claude"]:
            validate_runtime_capabilities({"nativeSettings": native})
        for native in ["org.example.independent-agent", "", None, True, {"mode": "custom"}]:
            with self.subTest(native=native), self.assertRaisesRegex(ValueError, "nativeSettings"):
                validate_runtime_capabilities({"nativeSettings": native})

    def test_session_recovery_and_retired_ops_follow_shared_vectors(self):
        vectors = json.loads((Path(__file__).resolve().parents[2] / "tests/vectors/ncp2-pointer-contract.json").read_text())
        for entry in vectors["validSessionRecovery"]:
            with self.subTest(entry=entry):
                validate_session_recovery(entry["value"])
                self.assertEqual(effective_session_missing_policy(entry["value"]), entry["effectiveOnMissing"])
        for value in vectors["invalidSessionRecovery"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_session_recovery(value)
        for op in vectors["retiredMirrorOps"]:
            self.assertTrue(is_ncp2_retired_mirror_op(op))
        for op in vectors["activeOps"]:
            self.assertFalse(is_ncp2_retired_mirror_op(op))

    def test_session_workspace_validation(self):
        from ncp import validate_session_workspace

        for good in [
            None,
            {"requested": "shared", "actual": "shared", "status": "ready", "path": "/repo"},
            {"requested": "isolated_writable", "actual": "isolated_writable", "status": "ready", "path": "/wt", "baseCommit": "abc1234", "recreated": True, "notice": "recreated"},
            {"requested": "isolated_writable", "actual": None, "status": "unsupported", "reason": "not_a_git_repository"},
            {"requested": "readonly_copy", "actual": None, "status": "failed", "reason": "copy error"},
        ]:
            with self.subTest(good=good):
                validate_session_workspace(good)
        for bad in [
            {},
            {"requested": "shared", "status": "ready"},
            {"requested": "shared", "actual": None, "status": "ready"},
            {"requested": "bad", "actual": "shared", "status": "ready"},
            {"requested": "shared", "actual": "shared", "status": "ready", "extra": 1},
            {"requested": "shared", "actual": "shared", "status": "ready", "path": " "},
            {"requested": "shared", "actual": "shared", "status": "ready", "recreated": "yes"},
            {"requested": "shared", "actual": "shared", "status": "ready", "notice": " "},
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_session_workspace(bad)
