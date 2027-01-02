import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

import ncp


class InteractiveArtifactsTests(unittest.TestCase):
    def test_catalog_exposes_interactive_fields(self):
        catalog = json.loads((ROOT / "tools/catalog.json").read_bytes())
        present = catalog["turn.artifacts"][0]
        self.assertEqual(present["name"], "agent_hub_present_files")
        props = present["inputSchema"]["properties"]["files"]["items"]["properties"]
        for field in ("appId", "summary", "assets", "capabilities"):
            self.assertIn(field, props)
        self.assertEqual(props["capabilities"]["items"]["enum"], list(ncp.INTERACTIVE_CAPABILITIES))
        self.assertEqual(props["assets"]["maxItems"], ncp.INTERACTIVE_MAX_ASSET_REFS)

    def test_normalize_attachment_artifact_valid_and_canonical(self):
        id1 = "11111111-1111-4111-8111-111111111111"
        id2 = "22222222-2222-4222-8222-222222222222"
        got = ncp.normalize_attachment_artifact({
            "title": " Storyboard ",
            "role": "interactive",
            "app": {
                "appId": "storyboard-v1",
                "summary": "Compare frames",
                "capabilities": ["media.image.generate", "ui.message"],
                "assetIds": [id1.upper(), id2],
                "assetAliases": {id1.upper(): "frame-1"},
            },
        })
        self.assertEqual(got["title"], "Storyboard")
        self.assertEqual(
            got["app"]["capabilities"],
            ["assets.read", "chat.compose", "media.image.generate", "state.store", "ui.message"],
        )
        self.assertEqual(got["app"]["assetIds"], [id1, id2])
        self.assertEqual(got["app"]["assetAliases"], {id1: "frame-1"})

        minimal = ncp.normalize_attachment_artifact({"role": "interactive"})
        self.assertEqual(minimal["app"]["capabilities"], ["assets.read", "chat.compose", "state.store"])

    def test_normalize_attachment_artifact_rejects_invalid(self):
        id1 = "11111111-1111-4111-8111-111111111111"
        id2 = "22222222-2222-4222-8222-222222222222"
        bad_cases = [
            {},
            {"role": "unknown"},
            {"role": "report", "app": {"appId": "x"}},
            {"role": "interactive", "app": {"appId": "Bad_Upper"}},
            {"role": "interactive", "app": {"capabilities": ["shell.exec"]}},
            {"role": "interactive", "app": {"capabilities": ["ui.message", "ui.message"]}},
            {"role": "interactive", "app": {"assetIds": ["not-uuid"]}},
            {"role": "interactive", "app": {"assetIds": [id1, id1.upper()]}},
            {"role": "interactive", "app": {"assetIds": [id1], "assetAliases": {id2: "x"}}},
            {"role": "interactive", "title": "bad\nline"},
        ]
        for case in bad_cases:
            with self.subTest(case=case):
                with self.assertRaises(ValueError):
                    ncp.normalize_attachment_artifact(case)

    def test_validate_interactive_message_context(self):
        id1 = "11111111-1111-4111-8111-111111111111"
        ctx = ncp.validate_interactive_message_context({
            "appId": "storyboard",
            "artifactAttachmentId": id1.upper(),
            "selectedAssetIds": [id1],
            "data": {"selected": [1, 2]},
        })
        self.assertEqual(ctx["artifactAttachmentId"], id1)
        with self.assertRaises(ValueError):
            ncp.validate_interactive_message_context({"artifactAttachmentId": "bad"})
        with self.assertRaises(ValueError):
            ncp.validate_interactive_message_context({"artifactAttachmentId": id1, "extra": 1})

    def test_scoped_publication(self):
        default = ncp.normalize_attachment_artifact({"role": "interactive"})["app"]
        self.assertEqual((default["presentation"], default["agentState"]), ("card", "none"))
        for bad in [{"presentation": "stage"}, {"agentState": "publish"}, {"agentState": "read"}]:
            with self.assertRaises(ValueError):
                ncp.normalize_attachment_artifact({"role": "interactive", "app": bad})
        get = dict(action="get", artifactAttachmentId="aaaaaaaa-1111-4111-8111-111111111111")
        self.assertEqual(ncp.validate_app_state_args(get), get)
        args = dict(action="publish", artifactAttachmentId="aaaaaaaa-1111-4111-8111-111111111111",
                    operationId="op-1", expectedVersion=1, expectedRevision=0, content={"x": "x"*65528})
        self.assertEqual(ncp.validate_app_state_args(args), args)
        for extra in [dict(content={"x": "x"*65529}), dict(content=[]), dict(expectedVersion=0),
                      dict(expectedRevision=True), dict(action="get"), dict(operationId="a b"),
                      dict(conversationId="foreign"), dict(stateKey="app:other")]:
            with self.assertRaises(ValueError):
                ncp.validate_app_state_args({**args, **extra})


if __name__ == "__main__":
    unittest.main()
