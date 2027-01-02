# SPDX-License-Identifier: MIT
"""Nilo Connector Protocol 1.2, hub-http-v1 profile. Python 3.10+, stdlib only.

Credentials arrive through a private stdin pipe; never persist or print Bootstrap.
DurableRunner is a small synchronous reference for short work (<60 seconds).
"""
from __future__ import annotations

import dataclasses
import hashlib
import ipaddress
import json
import math
import os
from datetime import datetime
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Callable, TextIO
import urllib.error
import urllib.parse
import urllib.request
import uuid


VERSION = "1.4.0"
SUPPORTED_PROTOCOLS = (
    {"major": 1, "minor": 0},
    {"major": 1, "minor": 1},
    {"major": 1, "minor": 2},
    {"major": 1, "minor": 3},
    {"major": 1, "minor": 4},
)
INTERACTIVE_BRIDGE_PROTOCOL = "nilo.app/v1"
INTERACTIVE_MCP_APPS_COMPAT = "2026-01-26"
ARTIFACT_ROLES = ("report", "preview", "deliverable", "data", "interactive")
INTERACTIVE_DEFAULT_CAPABILITIES = ("assets.read", "state.store", "chat.compose")
INTERACTIVE_EXPLICIT_CAPABILITIES = (
    "ui.message",
    "media.image.generate",
    "media.speech.generate",
    "space.items.read",
    "space.items.create",
)
INTERACTIVE_CAPABILITIES = INTERACTIVE_DEFAULT_CAPABILITIES + INTERACTIVE_EXPLICIT_CAPABILITIES
INTERACTIVE_MAX_ASSET_REFS = 50
INTERACTIVE_MAX_CAPABILITIES = 16
INTERACTIVE_MAX_HTML_BYTES = 2 * 1024 * 1024
INTERACTIVE_MAX_MEDIA_BYTES = 16 * 1024 * 1024
INTERACTIVE_MAX_CONTENT_BYTES = 64 * 1024
INTERACTIVE_MAX_STATE_BYTES = 256 * 1024
INTERACTIVE_MAX_CONTEXT_BYTES = 16 * 1024
_INTERACTIVE_APP_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_CANONICAL_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
RUNTIME_MODEL_SCOPES = ("draft", "conversation", "defaults")
WORKSPACE_MODES = ("shared", "isolated_writable", "readonly_copy")
WORKSPACE_OUTCOME_STATUSES = ("ready", "unsupported", "failed")
# Compatibility contract ids, not Connector identities or arbitrary settings namespaces.
# Kept in this standalone SDK module so existing copied SDKs and zipapps remain self-contained.
RUNTIME_NATIVE_SETTINGS = ("codex", "claude")
RUNTIME_MAX_INPUT_LENGTH = 1_000_000
RUNTIME_MAX_COMMANDS = 64
_RUNTIME_COMMAND = re.compile(r"/[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
WORK_ERROR_SESSION_MISSING = "session_missing"
SESSION_MISSING_POLICIES = ("require_decision", "new_session_with_notice")
NCP2_RETIRED_MIRROR_OPS = ("coding.session.upsert", "catalog.upsert", "native.ingest")


def is_ncp2_retired_mirror_op(op: str) -> bool:
    """True when op is an NCP 1.x mirror-sync write retired from NCP 2.0."""
    return isinstance(op, str) and op in NCP2_RETIRED_MIRROR_OPS


def validate_session_recovery(value) -> None:
    """Validate a sessionRecovery declaration shared by manifests, NCP 2 hello, and runtime reports."""
    if not isinstance(value, dict) or not set(value) <= {"resumeByRef", "onMissing"}:
        raise ValueError("sessionRecovery")
    if "resumeByRef" not in value or not isinstance(value["resumeByRef"], bool):
        raise ValueError("resumeByRef")
    if "onMissing" in value:
        on_missing = value["onMissing"]
        if not isinstance(on_missing, str) or on_missing not in SESSION_MISSING_POLICIES:
            raise ValueError("onMissing")
        if value["resumeByRef"] is True and on_missing == "new_session_with_notice":
            raise ValueError("onMissing")


def effective_session_missing_policy(value: dict) -> str:
    """Return the effective missing-session policy after validating sessionRecovery."""
    validate_session_recovery(value)
    if "onMissing" in value:
        return value["onMissing"]
    return "require_decision" if value["resumeByRef"] else "new_session_with_notice"


def validate_turn_runtime(value) -> None:
    """Validate the nullable observation shared by coding sessions and inputs."""
    if value is None:
        return
    if not isinstance(value, dict) or value.keys() != {"model", "effort", "settings"}:
        raise ValueError("turnRuntime")
    for key, limit in (("model", 256), ("effort", 64)):
        text = value[key]
        if text is not None and (not isinstance(text, str) or not 1 <= len(text) <= limit):
            raise ValueError(key)
    settings = value["settings"]
    if (not isinstance(settings, dict) or len(settings) > 16
            or any(not isinstance(k, str) or not isinstance(v, (str, bool)) for k, v in settings.items())):
        raise ValueError("settings")


def validate_session_failure(value) -> None:
    """Validate the nullable classified failure of a failed coding session."""
    if value is None:
        return
    if not isinstance(value, dict) or not value.keys() <= {"reason", "resetsAt", "scope"}:
        raise ValueError("failure")
    reason = value.get("reason")
    if not isinstance(reason, str) or not 1 <= len(reason) <= 64:
        raise ValueError("reason")
    resets = value.get("resetsAt")
    if resets is not None:
        try:
            if not isinstance(resets, str) or "T" not in resets:
                raise ValueError
            datetime.fromisoformat(resets.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("resetsAt") from None
    scope = value.get("scope")
    if scope is not None and (not isinstance(scope, str) or not scope.strip() or len(scope) > 60):
        raise ValueError("scope")


def validate_session_workspace(value) -> None:
    """Validate a Connector-reported workspace provisioning outcome on a coding session."""
    if value is None:
        return
    if not isinstance(value, dict) or not value.keys() <= {"requested", "actual", "status", "path", "reason", "baseCommit", "recreated", "notice"}:
        raise ValueError("workspace")
    if value.get("requested") not in WORKSPACE_MODES:
        raise ValueError("requested")
    status = value.get("status")
    if status not in WORKSPACE_OUTCOME_STATUSES:
        raise ValueError("status")
    if "actual" not in value:
        raise ValueError("actual")
    actual = value["actual"]
    if status == "ready":
        if actual not in WORKSPACE_MODES:
            raise ValueError("actual")
    elif actual is not None and actual not in WORKSPACE_MODES:
        raise ValueError("actual")
    path = value.get("path")
    if path is not None and (not isinstance(path, str) or not path.strip() or len(path) > 2048):
        raise ValueError("path")
    reason = value.get("reason")
    if reason is not None and (not isinstance(reason, str) or not reason.strip() or len(reason) > 200):
        raise ValueError("reason")
    base_commit = value.get("baseCommit")
    if base_commit is not None and (not isinstance(base_commit, str) or not base_commit.strip() or len(base_commit) > 64):
        raise ValueError("baseCommit")
    recreated = value.get("recreated")
    if recreated is not None and not isinstance(recreated, bool):
        raise ValueError("recreated")
    notice = value.get("notice")
    if notice is not None and (not isinstance(notice, str) or not notice.strip() or len(notice) > 1000):
        raise ValueError("notice")


def _bounded_text(value) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 200


def _valid_display_line(value, max_len: int) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= max_len
        and value.strip() == value
        and all(ord(ch) >= 0x20 and ord(ch) != 0x7F for ch in value)
    )


def normalize_attachment_artifact(value: dict) -> dict:
    """Validate and canonicalize write-once per-message attachment artifact metadata."""
    if not isinstance(value, dict) or not set(value) <= {"title", "role", "app"}:
        raise ValueError("attachmentArtifact")
    out: dict = {}
    if "title" in value and value["title"] is not None:
        title = value["title"].strip() if isinstance(value["title"], str) else None
        if not _valid_display_line(title, 160):
            raise ValueError("title")
        out["title"] = title
    role = None
    if "role" in value and value["role"] is not None:
        role = value["role"].strip() if isinstance(value["role"], str) else None
        if role not in ARTIFACT_ROLES:
            raise ValueError("role")
        out["role"] = role
    raw_app = value.get("app")
    if raw_app is None:
        if not out:
            raise ValueError("attachmentArtifact")
        if role == "interactive":
            out["app"] = {"presentation": "card", "agentState": "none", "capabilities": sorted(INTERACTIVE_DEFAULT_CAPABILITIES)}
        return out
    if role != "interactive" or not isinstance(raw_app, dict):
        raise ValueError("app")
    if not set(raw_app) <= {"appId", "summary", "capabilities", "assetIds", "assetAliases", "presentation", "agentState"}:
        raise ValueError("app")
    app: dict = {}
    if "appId" in raw_app and raw_app["appId"] is not None:
        app_id = raw_app["appId"].strip() if isinstance(raw_app["appId"], str) else ""
        if not _INTERACTIVE_APP_ID.fullmatch(app_id):
            raise ValueError("appId")
        app["appId"] = app_id
    app["presentation"] = raw_app.get("presentation", "card")
    app["agentState"] = raw_app.get("agentState", "none")
    if app["presentation"] not in ("card", "inline"):
        raise ValueError("presentation")
    if app["agentState"] not in ("none", "publish") or (app["agentState"] == "publish" and not app.get("appId")):
        raise ValueError("agentState")
    if "summary" in raw_app and raw_app["summary"] is not None:
        summary = raw_app["summary"].strip() if isinstance(raw_app["summary"], str) else None
        if not _valid_display_line(summary, 200):
            raise ValueError("summary")
        app["summary"] = summary
    caps = set(INTERACTIVE_DEFAULT_CAPABILITIES)
    if "capabilities" in raw_app and raw_app["capabilities"] is not None:
        raw_caps = raw_app["capabilities"]
        if not isinstance(raw_caps, list) or len(raw_caps) > INTERACTIVE_MAX_CAPABILITIES:
            raise ValueError("capabilities")
        seen_caps: set[str] = set()
        for cap in raw_caps:
            if not isinstance(cap, str) or cap not in INTERACTIVE_CAPABILITIES or cap in seen_caps:
                raise ValueError("capabilities")
            seen_caps.add(cap)
            caps.add(cap)
    app["capabilities"] = sorted(caps)
    asset_seen: set[str] = set()
    if "assetIds" in raw_app and raw_app["assetIds"] is not None:
        raw_assets = raw_app["assetIds"]
        if not isinstance(raw_assets, list) or len(raw_assets) > INTERACTIVE_MAX_ASSET_REFS:
            raise ValueError("assetIds")
        canonical_assets = []
        for aid in raw_assets:
            if not isinstance(aid, str) or not _CANONICAL_UUID.fullmatch(aid):
                raise ValueError("assetIds")
            lower = aid.lower()
            if lower in asset_seen:
                raise ValueError("assetIds")
            asset_seen.add(lower)
            canonical_assets.append(lower)
        if canonical_assets:
            app["assetIds"] = canonical_assets
    if "assetAliases" in raw_app and raw_app["assetAliases"] is not None:
        raw_aliases = raw_app["assetAliases"]
        if not isinstance(raw_aliases, dict) or len(raw_aliases) > INTERACTIVE_MAX_ASSET_REFS:
            raise ValueError("assetAliases")
        aliases: dict[str, str] = {}
        for aid, alias in raw_aliases.items():
            if not isinstance(aid, str) or aid.lower() not in asset_seen:
                raise ValueError("assetAliases")
            trimmed = alias.strip() if isinstance(alias, str) else None
            if not _valid_display_line(trimmed, 120):
                raise ValueError("assetAliases")
            aliases[aid.lower()] = trimmed
        if aliases:
            app["assetAliases"] = aliases
    out["app"] = app
    return out


def validate_app_state_args(value: dict) -> dict:
    """Check model arguments before adding the current conversation."""
    if not isinstance(value, dict) or value.get("action") not in ("get", "publish"):
        raise ValueError("action")
    aid = value.get("artifactAttachmentId")
    if not isinstance(aid, str) or not _CANONICAL_UUID.fullmatch(aid):
        raise ValueError("artifactAttachmentId")
    keys = {"action", "artifactAttachmentId"}
    if value["action"] == "publish":
        keys.update(("operationId", "expectedVersion", "expectedRevision", "content"))
        op = value.get("operationId")
        if not isinstance(op, str) or not re.fullmatch(r"[!-~]{1,128}", op):
            raise ValueError("operationId")
        for key, low, high in (("expectedVersion", 1, 2**31 - 1), ("expectedRevision", 0, 2**53 - 1)):
            if type(value.get(key)) is not int or not low <= value[key] <= high:
                raise ValueError(key)
        content = value.get("content")
        if not isinstance(content, dict):
            raise ValueError("content")
        encoded = json.dumps(content, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(encoded.encode()) > INTERACTIVE_MAX_CONTENT_BYTES:
            raise ValueError("state_too_large")
    if set(value) != keys:
        raise ValueError("appState")
    return {**value, "artifactAttachmentId": aid.lower()}


def validate_interactive_message_context(value: dict) -> dict:
    """Validate structured context submitted from an interactive artifact view."""
    if not isinstance(value, dict) or not set(value) <= {"appId", "artifactAttachmentId", "selectedAssetIds", "data"}:
        raise ValueError("interactiveContext")
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > INTERACTIVE_MAX_CONTEXT_BYTES:
        raise ValueError("interactiveContext")
    out: dict = {}
    if "appId" in value and value["appId"] is not None:
        app_id = value["appId"].strip() if isinstance(value["appId"], str) else ""
        if not _INTERACTIVE_APP_ID.fullmatch(app_id):
            raise ValueError("appId")
        out["appId"] = app_id
    aid = value.get("artifactAttachmentId")
    if not isinstance(aid, str) or not _CANONICAL_UUID.fullmatch(aid):
        raise ValueError("artifactAttachmentId")
    out["artifactAttachmentId"] = aid.lower()
    if "selectedAssetIds" in value and value["selectedAssetIds"] is not None:
        raw_ids = value["selectedAssetIds"]
        if not isinstance(raw_ids, list) or len(raw_ids) > INTERACTIVE_MAX_ASSET_REFS:
            raise ValueError("selectedAssetIds")
        seen: set[str] = set()
        ids = []
        for item in raw_ids:
            if not isinstance(item, str) or not _CANONICAL_UUID.fullmatch(item):
                raise ValueError("selectedAssetIds")
            lower = item.lower()
            if lower in seen:
                raise ValueError("selectedAssetIds")
            seen.add(lower)
            ids.append(lower)
        out["selectedAssetIds"] = ids
    if "data" in value:
        out["data"] = value["data"]
    return out


def validate_generic_runtime_capabilities(capabilities: dict) -> None:
    """Validate generic NCP 1.2 extensions; the enclosing boundary validates other fields."""
    if not isinstance(capabilities, dict):
        raise ValueError("capabilities")
    if "maxInputLength" in capabilities:
        n = capabilities["maxInputLength"]
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= RUNTIME_MAX_INPUT_LENGTH:
            raise ValueError("maxInputLength")
    if "modelScopes" in capabilities:
        scopes = capabilities["modelScopes"]
        if (not isinstance(scopes, list) or len(set(map(str, scopes))) != len(scopes)
                or any(scope not in RUNTIME_MODEL_SCOPES for scope in scopes)):
            raise ValueError("modelScopes")
    if "boundSessionSettings" in capabilities and not isinstance(capabilities["boundSessionSettings"], bool):
        raise ValueError("boundSessionSettings")
    if "nextTurnSettings" in capabilities:
        keys = capabilities["nextTurnSettings"]
        if (not isinstance(keys, list) or len(keys) > 64
                or any(not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,63}", key) for key in keys)
                or len(set(keys)) != len(keys)):
            raise ValueError("nextTurnSettings")
    if "reviewUncommitted" in capabilities:
        enabled = capabilities["reviewUncommitted"]
        if not isinstance(enabled, bool) or enabled and capabilities.get("reviewChanges") is not True:
            raise ValueError("reviewUncommitted")
    if "liveTurnSettings" in capabilities:
        keys, next_keys = capabilities["liveTurnSettings"], capabilities.get("nextTurnSettings")
        if (capabilities.get("updateSettings") is not True or not isinstance(keys, list)
                or not isinstance(next_keys, list) or len(keys) > 64
                or any(not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,63}", key)
                       or key not in next_keys for key in keys)
                or len(set(keys)) != len(keys)):
            raise ValueError("liveTurnSettings")
    if "nextTurnModel" in capabilities:
        enabled = capabilities["nextTurnModel"]
        if not isinstance(enabled, bool) or (enabled and capabilities.get("switchModel") is not True):
            raise ValueError("nextTurnModel")
    if "sessionRecovery" in capabilities:
        validate_session_recovery(capabilities["sessionRecovery"])
    if "workspaceModes" in capabilities:
        modes = capabilities["workspaceModes"]
        if (not isinstance(modes, list) or len(modes) > len(WORKSPACE_MODES)
                or len(set(map(str, modes))) != len(modes)
                or any(not isinstance(mode, str) or mode not in WORKSPACE_MODES for mode in modes)):
            raise ValueError("workspaceModes")
    if "commands" in capabilities:
        commands = capabilities["commands"]
        if not isinstance(commands, list) or len(commands) > RUNTIME_MAX_COMMANDS:
            raise ValueError("commands")
        seen = set()
        for item in commands:
            if (not isinstance(item, dict) or not set(item) <= {"command", "description", "usage", "newTopic"}
                    or not isinstance(item.get("command"), str) or not _RUNTIME_COMMAND.fullmatch(item["command"])
                    or item["command"].lower() in seen or not _bounded_text(item.get("description"))
                    or ("usage" in item and not _bounded_text(item["usage"]))
                    or ("newTopic" in item and not isinstance(item["newTopic"], bool))):
                raise ValueError("commands")
            seen.add(item["command"].lower())


def _validate_native_runtime_capabilities(capabilities: dict) -> None:
    """Existing native contract boundary; custom Connectors omit nativeSettings."""
    if "nativeSettings" in capabilities and capabilities["nativeSettings"] not in RUNTIME_NATIVE_SETTINGS:
        raise ValueError("nativeSettings")


def validate_runtime_capabilities(capabilities: dict) -> None:
    """Compatibility entry point for generic and existing native capability contracts."""
    if not isinstance(capabilities, dict):
        raise ValueError("capabilities")
    _validate_native_runtime_capabilities(capabilities)
    validate_generic_runtime_capabilities(capabilities)


def starts_new_topic(commands, text: str) -> bool:
    """True when text's first word is a declared newTopic command, optionally followed by @name."""
    words = text.split()
    if not words:
        return False
    head = words[0].lower().split("@", 1)[0]
    return any(item.get("newTopic") is True and item.get("command", "").lower() == head for item in commands or [])


def validate_runtime_selection(selection: dict, report: dict) -> None:
    """Validate a frozen selection against current choices before native work.

    This is validation only: the Connector still owns durable apply-once state,
    ordering and recovery. Model scope authorization occurs when Hub freezes the
    explicit draft or inherited defaults, whose provenance is not in this value.
    """
    def invalid():
        raise ValueError("Session selection is invalid or no longer supported")

    def text(value, limit=256):
        return isinstance(value, str) and 0 < len(value.encode("utf-8")) <= limit

    def scalar(value):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                return math.isfinite(value)
            except OverflowError:
                return False
        return (value is None or isinstance(value, bool)
                or isinstance(value, str) and len(value.encode("utf-8")) <= 1024)

    def same(left, right):
        # JSON booleans are not numbers, unlike Python's True == 1.
        if isinstance(left, bool) != isinstance(right, bool):
            return False
        return left == right

    caps = report.get("capabilities", {})
    if (caps.get("sessionSelection") is not True or not isinstance(selection, dict)
            or not set(selection) <= {"model", "effort", "settings"}):
        invalid()
    if "model" in selection:
        model = selection["model"]
        if (not isinstance(model, dict) or set(model) != {"model", "provider"}
                or not text(model.get("model")) or not text(model.get("provider"))):
            invalid()
        choice = next((item for item in report.get("models", [])
                       if item.get("model") == model["model"] and item.get("provider") == model["provider"]), None)
        if caps.get("switchModel") is not True or choice is None:
            invalid()
        if "effort" in selection and (not text(selection["effort"]) or caps.get("reasoning") is not True
                or not any(item.get("id") == selection["effort"] for item in choice.get("reasoningEfforts", []))):
            invalid()
    elif "effort" in selection:
        invalid()
    if "settings" in selection:
        settings = selection["settings"]
        if (not isinstance(settings, dict) or len(settings) > 64
                or settings and caps.get("updateSettings") is not True):
            invalid()
        allowed = (report.get("settings") or {}).get("allowed", {})
        for key, value in settings.items():
            if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,63}", key)
                    or not scalar(value) or not any(same(option, value) for option in allowed.get(key, []))):
                invalid()


class ProtocolError(RuntimeError):
    """Safe to log: intentionally excludes response bodies and credentials."""

    def __init__(self, code: str, status: int = 0):
        self.code = code if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,80}", code) else "protocol_error"
        self.status = status
        super().__init__(f"{self.code} (HTTP {status})" if status else self.code)


class TransportError(ProtocolError):
    def __init__(self):
        super().__init__("transport_unavailable")


class SafeToRetry(Exception):
    """Raise ONLY when the upstream action certainly has not started."""


@dataclasses.dataclass(repr=False, frozen=True)
class Bootstrap:
    hub_url: str
    token: str
    instance_id: str
    agent_id: str
    connector_id: str
    manifest: dict
    state_dir: Path
    management_token: str | None = None

    def __repr__(self) -> str:
        return "Bootstrap(<private>)"

    @classmethod
    def read(cls, stream: TextIO | None = None) -> Bootstrap:
        stream = stream or sys.stdin
        line = stream.readline(131073)
        try:
            if len(line) > 131072:
                raise ValueError()
            value = json.loads(line)
            if value["protocol"] != "nilo-connector-bootstrap" or value["version"] != 1:
                raise ValueError()
            hub_url = validate_hub_url(value["hubUrl"])
            token = value["token"]
            if not isinstance(token, str) or not token or len(token) > 4096 or any(c.isspace() for c in token):
                raise ValueError()
            instance_id = str(uuid.UUID(value["instanceId"]))
            agent_id = str(uuid.UUID(value["agentId"]))
            manifest = value["manifest"]
            if not isinstance(manifest, dict) or manifest["id"] != value["connectorId"]:
                raise ValueError()
            state_dir = Path(value["stateDir"])
            if not state_dir.is_absolute():
                raise ValueError()
            management = value.get("managementToken")
            if "runtime.manage" in manifest.get("capabilities", []):
                if (not isinstance(management, str) or not management or len(management) > 4096
                        or any(c.isspace() for c in management) or management == token):
                    raise ValueError()
            elif management is not None:
                raise ValueError()
            return cls(hub_url, token, instance_id, agent_id, manifest["id"], manifest, state_dir, management)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ProtocolError("invalid_bootstrap") from None


def validate_hub_url(value: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(value)
        if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/"):
            raise ValueError()
        if not parsed.hostname or parsed.port == 0:
            raise ValueError()
        if parsed.scheme != "https":
            loopback = parsed.hostname == "localhost"
            try:
                loopback = loopback or ipaddress.ip_address(parsed.hostname).is_loopback
            except ValueError:
                pass
            if parsed.scheme != "http" or not loopback:
                raise ValueError()
        return value.rstrip("/")
    except (ValueError, TypeError, AttributeError):
        raise ProtocolError("invalid_hub_url") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # In particular, never forward Authorization to another origin.
        return None


class Client:
    def __init__(self, bootstrap: Bootstrap, *, attempts: int = 3):
        self.bootstrap = bootstrap
        self.attempts = max(1, min(attempts, 5))
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        self.ready = False
        self.last_heartbeat = 0.0

    def request(self, method: str, path: str, body=None):
        if not path.startswith("/api/connector/") or "#" in path or "\r" in path or "\n" in path:
            raise ProtocolError("invalid_path")
        data = None if body is None else json.dumps(body, separators=(",", ":")).encode()
        if data is not None and len(data) > 131072:
            raise ProtocolError("payload_too_large")
        headers = {"Authorization": "Bearer " + self.bootstrap.token,
                   "X-Nilo-Connector-Instance": self.bootstrap.instance_id,
                   "Accept": "application/json", "Content-Type": "application/json"}
        management = path.split("?", 1)[0] == "/api/connector/handshake" or path.startswith((
            "/api/connector/runtime/", "/api/connector/coding/", "/api/connector/native/"))
        if management and "runtime.manage" in self.bootstrap.manifest.get("capabilities", []):
            if not self.bootstrap.management_token:
                raise ProtocolError("management_credential_required")
            headers["X-Agent-Hub-Management-Token"] = self.bootstrap.management_token
        for attempt in range(self.attempts):
            request = urllib.request.Request(self.bootstrap.hub_url + path, data=data, headers=headers, method=method)
            try:
                with self.opener.open(request, timeout=25) as response:
                    raw = response.read(1048577)
                    if len(raw) > 1048576:
                        raise ProtocolError("response_too_large")
                    if not raw:
                        return None
                    try:
                        return json.loads(raw)
                    except (ValueError, UnicodeError):
                        raise ProtocolError("invalid_response") from None
            except urllib.error.HTTPError as error:
                try:
                    value = json.loads(error.read(4096))
                    nested = value.get("error", {})
                    code = nested.get("code", "request_failed") if isinstance(nested, dict) else nested
                except (ValueError, UnicodeError, AttributeError):
                    code = "request_failed"
                finally:
                    error.close()
                if error.code not in (429, 502, 503, 504) or attempt + 1 == self.attempts:
                    raise ProtocolError(code, error.code) from None
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
                if attempt + 1 == self.attempts:
                    raise TransportError() from None
            time.sleep(min(0.2 * (2 ** attempt), 2))
        raise TransportError()

    def handshake(self):
        value = self.request("POST", "/api/connector/handshake", {
            "connector": self.bootstrap.manifest, "instanceId": self.bootstrap.instance_id})
        protocol = value.get("protocol") if isinstance(value, dict) else None
        declared = self.bootstrap.manifest.get("protocol", {})
        if (not isinstance(value, dict) or value.get("instanceId") != self.bootstrap.instance_id
                or value.get("agentId") != self.bootstrap.agent_id
                or protocol not in SUPPORTED_PROTOCOLS
                or protocol != declared):
            raise ProtocolError("handshake_mismatch")
        self.ready = True
        self.last_heartbeat = time.monotonic()
        return value

    def heartbeat(self):
        value = self.request("POST", "/api/connector/heartbeat", {})
        self.last_heartbeat = time.monotonic()
        return value

    def disconnect(self):
        value = self.request("POST", "/api/connector/disconnect", {})
        self.ready = False
        return value

    def maintain(self):
        if not self.ready:
            self.handshake()
        elif time.monotonic() - self.last_heartbeat >= 25:
            try:
                self.heartbeat()
            except ProtocolError as error:
                if error.status != 409 or error.code != "connector_instance_invalid":
                    raise
                # An expired lease may still belong to this exact process.
                # Hub rejects retired/replaced identities; never rotate the UUID
                # or replay upstream work to recover from that rejection.
                self.handshake()

    def poll(self, poll_id: str, wait: int = 20) -> list[dict]:
        self.maintain()
        poll_id = str(uuid.UUID(poll_id))
        query = urllib.parse.urlencode({"wait": max(0, min(wait, 20)), "pollId": poll_id})
        value = self.request("GET", "/api/connector/inbox?" + query)
        if not isinstance(value, dict) or not isinstance(value.get("deliveries"), list):
            raise ProtocolError("invalid_response")
        return value["deliveries"]

    def send(self, conversation_id: str, text: str, client_message_id: str):
        conversation_id = str(uuid.UUID(conversation_id))
        client_message_id = str(uuid.UUID(client_message_id))
        return self.request("POST", f"/api/connector/conversations/{conversation_id}/messages", {
            "text": text, "clientMessageId": client_message_id})

    def ack(self, delivery_id: str, *, ok: bool, uncertain: bool = False, error: str = ""):
        delivery_id = str(uuid.UUID(delivery_id))
        if ok and uncertain:
            raise ValueError("successful acknowledgement cannot be uncertain")
        body = {"ok": ok}
        if uncertain:
            body["uncertain"] = True
        if error:
            body["error"] = error
        return self.request("POST", f"/api/connector/deliveries/{delivery_id}/ack", body)


class Journal:
    """Exclusive, private SQLite journal; no bearer token is ever stored here."""

    def __init__(self, bootstrap: Bootstrap):
        self.directory = bootstrap.state_dir
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.directory.is_symlink():
            raise ProtocolError("unsafe_state_directory")
        if os.name != "nt":
            info = self.directory.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ProtocolError("unsafe_state_directory")
        self.lock = self._private_file(self.directory / "connector.lock")
        try:
            if os.name == "nt":
                import msvcrt
                if os.fstat(self.lock).st_size == 0:
                    os.write(self.lock, b"0")
                os.lseek(self.lock, 0, os.SEEK_SET)
                msvcrt.locking(self.lock, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self.lock)
            self.lock = None
            raise ProtocolError("state_in_use") from None
        try:
            path = self.directory / "journal.sqlite3"
            os.close(self._private_file(path))
            # Parent mode 0700 also protects journal/WAL sidecars.
            self.db = sqlite3.connect(str(path))
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS deliveries (
                    id TEXT PRIMARY KEY, payload TEXT NOT NULL, state TEXT NOT NULL,
                    reply TEXT, reply_id TEXT NOT NULL, error TEXT
                );
            """)
            binding = hashlib.sha256(json.dumps([bootstrap.hub_url, bootstrap.agent_id, bootstrap.connector_id]).encode()).hexdigest()
            previous = self.get("binding")
            if previous is not None and previous != binding:
                raise ProtocolError("state_identity_mismatch")
            with self.db:
                self.set("binding", binding)
                # An upstream call may have happened before a crash. Never repeat it.
                self.db.execute("UPDATE deliveries SET state='uncertain',error='Execution outcome is unknown; reconcile before retrying.' WHERE state='running'")
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _private_file(path: Path) -> int:
        if path.is_symlink():
            raise ProtocolError("unsafe_state_file")
        fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        if os.name != "nt":
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                os.close(fd)
                raise ProtocolError("unsafe_state_file")
        return fd

    def get(self, key: str):
        row = self.db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set(self, key: str, value: str):
        self.db.execute("INSERT INTO metadata(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def poll_id(self) -> str:
        with self.db:
            poll_id = self.get("poll_id")
            if not poll_id:
                poll_id = str(uuid.uuid4())
                self.set("poll_id", poll_id)
        return poll_id

    def received(self, deliveries: list[dict]):
        with self.db:
            for delivery in deliveries:
                try:
                    delivery_id = str(uuid.UUID(delivery["id"]))
                    uuid.UUID(delivery["conversation"]["id"])
                    uuid.UUID(delivery["message"]["id"])
                    if not isinstance(delivery["message"]["text"], str):
                        raise ValueError()
                except (KeyError, ValueError, TypeError, AttributeError):
                    raise ProtocolError("invalid_delivery") from None
                reply_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "nilo-connector:reply:" + delivery_id))
                self.db.execute("INSERT OR IGNORE INTO deliveries(id,payload,state,reply_id) VALUES(?,?,'pending',?)", (delivery_id, json.dumps(delivery), reply_id))

    def active(self):
        return self.db.execute("SELECT * FROM deliveries WHERE state!='done' ORDER BY rowid").fetchall()

    def transition(self, delivery_id: str, state: str, reply=None, error=None):
        with self.db:
            self.db.execute("UPDATE deliveries SET state=?,reply=coalesce(?,reply),error=coalesce(?,error) WHERE id=?", (state, reply, error, delivery_id))

    def complete_poll(self):
        if not self.active():
            with self.db:
                self.db.execute("DELETE FROM metadata WHERE key='poll_id'")

    def close(self):
        db = getattr(self, "db", None)
        if db is not None:
            db.close()
            self.db = None
        lock = getattr(self, "lock", None)
        if lock is not None:
            os.close(lock)
            self.lock = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class DurableRunner:
    def __init__(self, client: Client, journal: Journal, handler: Callable[[dict, str], str]):
        self.client, self.journal, self.handler = client, journal, handler

    def _handle(self, row):
        delivery_id, state = row["id"], row["state"]
        delivery = json.loads(row["payload"])
        if state == "pending":
            for attempt in range(3):
                self.journal.transition(delivery_id, "running")
                try:
                    reply = self.handler(delivery, delivery_id)
                    if not isinstance(reply, str) or not reply.strip():
                        raise ValueError("empty reply")
                except SafeToRetry:
                    # This exception is a promise by the Connector author, not a
                    # deduction from a timeout or transport failure.
                    self.journal.transition(delivery_id, "pending")
                    if attempt < 2:
                        continue
                    self.journal.transition(delivery_id, "failed", error="Upstream did not start; retry budget exhausted.")
                    state = "failed"
                except Exception:
                    self.journal.transition(delivery_id, "uncertain", error="Execution outcome is unknown; reconcile before retrying.")
                    state = "uncertain"
                else:
                    self.journal.transition(delivery_id, "prepared", reply=reply)
                    state = "prepared"
                break
        if state in ("prepared", "sent"):
            if state == "prepared":
                current = self.journal.db.execute("SELECT * FROM deliveries WHERE id=?", (delivery_id,)).fetchone()
                self.client.send(delivery["conversation"]["id"], current["reply"], current["reply_id"])
                self.journal.transition(delivery_id, "sent")
            self.client.ack(delivery_id, ok=True)
        elif state in ("uncertain", "failed"):
            current = self.journal.db.execute("SELECT error FROM deliveries WHERE id=?", (delivery_id,)).fetchone()
            self.client.ack(delivery_id, ok=False, uncertain=state == "uncertain", error=current[0])
        else:
            raise ProtocolError("invalid_journal_state")
        self.journal.transition(delivery_id, "done")

    def run_once(self, *, wait: int = 20) -> int:
        self.client.maintain()
        rows = self.journal.active()
        if not rows:
            self.journal.received(self.client.poll(self.journal.poll_id(), wait))
            rows = self.journal.active()
        for row in rows:
            # A batch can outlast the lease even when each handler is short.
            # Refresh between upstream actions, before entering the next one.
            self.client.maintain()
            self._handle(row)
        self.journal.complete_poll()
        return len(rows)
