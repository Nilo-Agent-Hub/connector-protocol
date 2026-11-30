"""Read the packaged NCP host-tool definitions for a manifest capability."""
import json
from pathlib import Path


def host_tools(capability):
    path = Path(__file__).resolve().parents[1] / "tools" / "catalog.json"
    return json.loads(path.read_bytes())[capability]
