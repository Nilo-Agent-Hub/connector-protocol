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
