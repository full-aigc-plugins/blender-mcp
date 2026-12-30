"""Add-on and standalone Runtime must negotiate one immutable command contract."""

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from partme_blender_mcp.harness.mcp_adapter import (  # noqa: E402
    DescriptorBridge,
    McpAdapterError,
    build_tool_catalog,
    discover_bridge,
)
from partme_blender_mcp.harness.runtime import create_session, prepare_session_reconfiguration  # noqa: E402
from partme_blender_mcp.harness.runtime_contract import build_runtime_contract  # noqa: E402
from partme_blender_mcp.harness.transaction import TransactionManager  # noqa: E402
from partme_blender_mcp.harness.version import __version__  # noqa: E402


class RuntimeContractHandshakeTests(unittest.TestCase):
    def test_live_manifest_covers_every_public_command_and_control(self):
        bpy = SimpleNamespace(app=SimpleNamespace(version=(5, 2, 1), background=False, version_string="test"))
        controls = {"transaction.begin", "transaction.commit", "transaction.rollback"}
        public = {value for tool in build_tool_catalog()
                  for key, value in tool.get("_meta", {}).items()
                  if key in {"codexBlenderCommand", "codexBlenderControl"}}
        self.assertTrue(controls <= public)
        for mode in ("managed", "connector"):
            for enabled in (True, False):
                with self.subTest(mode=mode, enabled=enabled), tempfile.TemporaryDirectory() as folder:
                    tx = TransactionManager(capture=lambda: {}, restore=lambda _: None) if enabled else None
                    session = create_session(bpy, "contract-test", runtime_mode=mode,
                                             transactions=tx, approved_output_root=Path(folder))
                    self.addCleanup(session.revoke)
                    dispatch, capabilities, *_ = prepare_session_reconfiguration(
                        bpy, session, runtime_mode=mode, approved_output_root=Path(folder),
                        execution_policy=session.execution_policy)
                    self.addCleanup(dispatch.__self__.close)
                    for handler, manifest in ((session.dispatch, session.command_capabilities),
                                              (dispatch, capabilities)):
                        contract = build_runtime_contract(manifest)
                        names = {entry["command"] for entry in contract["capabilities"]}
                        self.assertEqual(public - names, set() if enabled else controls)
                        self.assertEqual(handler("session.capabilities", {})["result"]["commands"], manifest)
                        path = self._write_descriptor(folder, **contract)
                        bridge = DescriptorBridge(descriptor_path=path, sender=lambda _endpoint, _token, req: req)
                        for command in controls:
                            if enabled:
                                self.assertEqual(bridge.call(command, {}, transaction_id="trial")["command"], command)
                            else:
                                with self.assertRaises(McpAdapterError) as error:
                                    bridge.call(command, {}, transaction_id="trial")
                                self.assertEqual(error.exception.code, "ADDON_RUNTIME_CAPABILITY_MISMATCH")

    def _write_descriptor(self, folder: str, **overrides) -> Path:
        capabilities = [
            {"command": "scene.screenshot", "risk": "standard"},
            {"command": "session.status", "risk": "read"},
        ]
        descriptor = {
            "protocolVersion": "codex-blender/v1",
            "sessionId": "contract-test",
            "transport": "unix",
            "address": "/tmp/partme-contract-test.sock",
            "token": "private-token",
            "pid": os.getpid(),
            **build_runtime_contract(capabilities),
            **overrides,
        }
        path = Path(folder) / "contract-test.json"
        path.write_text(json.dumps(descriptor), encoding="utf-8")
        os.chmod(path, 0o600)
        return path

    def test_contract_is_order_independent_and_content_addressed(self):
        first = build_runtime_contract([
            {"command": "scene.screenshot", "risk": "standard"},
            {"command": "session.status", "risk": "read"},
        ])
        second = build_runtime_contract(list(reversed(first["capabilities"])))
        self.assertEqual(first, second)
        encoded = json.dumps(first["capabilities"], ensure_ascii=True,
                             separators=(",", ":"), sort_keys=True).encode("utf-8")
        self.assertEqual(first["capabilitiesSha256"], hashlib.sha256(encoded).hexdigest())

    def test_legacy_descriptor_fails_with_actionable_version_error(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self._write_descriptor(folder)
            descriptor = json.loads(path.read_text(encoding="utf-8"))
            for field in ("runtimeVersion", "harnessProtocolVersion", "capabilities", "capabilitiesSha256"):
                descriptor.pop(field)
            path.write_text(json.dumps(descriptor))
            os.chmod(path, 0o600)
            with self.assertRaises(McpAdapterError) as caught:
                DescriptorBridge(descriptor_path=path)._load()
        self.assertEqual(caught.exception.code, "ADDON_RUNTIME_VERSION_MISMATCH")

    def test_different_addon_version_fails_before_transport(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self._write_descriptor(folder, runtimeVersion="0.5.3")
            bridge = DescriptorBridge(descriptor_path=path, sender=lambda *_args, **_kwargs: self.fail("sent"))
            with self.assertRaises(McpAdapterError) as caught:
                bridge.call("scene.screenshot", {"path": "proof.png"})
        self.assertEqual(caught.exception.code, "ADDON_RUNTIME_VERSION_MISMATCH")
        self.assertIn(__version__, str(caught.exception))

    def test_discovery_preserves_single_version_mismatch(self):
        with tempfile.TemporaryDirectory() as folder:
            self._write_descriptor(folder, runtimeVersion="0.5.3")
            with self.assertRaises(McpAdapterError) as caught:
                discover_bridge(Path(folder))
        self.assertEqual(caught.exception.code, "ADDON_RUNTIME_VERSION_MISMATCH")

    def test_tampered_capability_manifest_fails_before_transport(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self._write_descriptor(folder, capabilitiesSha256="0" * 64)
            bridge = DescriptorBridge(descriptor_path=path, sender=lambda *_args, **_kwargs: self.fail("sent"))
            with self.assertRaises(McpAdapterError) as caught:
                bridge.call("scene.screenshot", {"path": "proof.png"})
        self.assertEqual(caught.exception.code, "ADDON_RUNTIME_CAPABILITY_MISMATCH")

    def test_undeclared_command_fails_before_transport(self):
        with tempfile.TemporaryDirectory() as folder:
            contract = build_runtime_contract([
                {"command": "session.status", "risk": "read"},
            ])
            path = self._write_descriptor(folder, **contract)
            bridge = DescriptorBridge(descriptor_path=path, sender=lambda *_args, **_kwargs: self.fail("sent"))
            with self.assertRaises(McpAdapterError) as caught:
                bridge.call("scene.screenshot", {"path": "proof.png"})
        self.assertEqual(caught.exception.code, "ADDON_RUNTIME_CAPABILITY_MISMATCH")


if __name__ == "__main__":
    unittest.main()
