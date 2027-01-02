import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
from host_tools import host_tools


class HostCatalogTests(unittest.TestCase):
    def test_every_new_declaration_has_canonical_tools(self):
        schema = json.loads((ROOT / "manifest.schema.json").read_bytes())
        current = schema["properties"]["capabilities"]["items"]["enum"]
        self.assertEqual(schema["properties"]["capabilities"]["maxItems"], len(set(current)))
        previous = schema["allOf"][-1]["then"]["properties"]["capabilities"]["items"]["enum"]
        catalog = json.loads((ROOT / "tools/catalog.json").read_bytes())
        self.assertEqual(set(current) - set(previous), set(catalog))
        names = set()
        for capability, definitions in catalog.items():
            self.assertTrue(definitions)
            self.assertEqual(json.dumps(host_tools(capability)), json.dumps(definitions))
            for tool in definitions:
                self.assertNotIn(tool["name"], names)
                names.add(tool["name"])
                self.assertEqual(tool["inputSchema"]["type"], "object")
                # Hosts convert the complete catalog to object shapes. One
                # conditional schema can prevent every tool from loading.
                self.assertFalse({"if", "then", "else"} & tool["inputSchema"].keys(), tool["name"])

    def test_interactive_publication_guidance(self):
        tool, = host_tools("interactive.state")
        schema = tool["inputSchema"]
        self.assertEqual(set(schema["required"]), {"action", "artifactAttachmentId"})
        self.assertFalse(schema["additionalProperties"])
        for key in ("expectedVersion", "expectedRevision", "operationId", "content"):
            self.assertIn("publish only", schema["properties"][key]["description"])

    def test_shared_conversation_has_no_model_supplied_origin(self):
        tools = host_tools("bot.self")
        self.assertEqual(tools[0]["name"], "agent_hub_self")
        say, = [t for t in tools if t["name"] == "agent_hub_say"]
        schema = say["inputSchema"]
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["required"], ["action"])
        props = schema["properties"]
        self.assertEqual(set(props), {"action", "operationId", "purpose", "text",
            "replacesMessageId", "files", "to", "wake", "when", "reason",
            "before", "after", "limit"})
        self.assertEqual(props["action"]["enum"], ["publish", "tell", "wake", "read"])
        self.assertEqual(props["purpose"]["enum"], ["ack", "answer", "proactive", "correction"])
        self.assertEqual(props["to"]["items"]["format"], "uuid")
        self.assertTrue(props["to"]["uniqueItems"])
        self.assertEqual(props["files"]["maxItems"], 10)
        self.assertEqual(props["operationId"]["maxLength"], 128)
        self.assertEqual(props["limit"]["maximum"], 200)
