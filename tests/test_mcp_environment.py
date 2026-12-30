"""外部解释器发现与只读、失败保护。"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from addon.partme_blender_mcp import mcp_environment as env
from addon.partme_blender_mcp.remote import RemoteListenerManager


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        config = patch.dict(os.environ, {"PARTME_BLENDER_MCP_CACHE": str(self.root),
                                        "PARTME_BLENDER_MCP_PYTHON": "", "PATH": ""})
        config.start()
        self.addCleanup(config.stop)
        self.prefs = SimpleNamespace(mcp_python="", mcp_entrypoint="")

    def test_cache_without_path_and_do_not_resolve_virtualenv_link(self):
        python = env.venv_python(self.root / "runtime/vtest/venv")
        python.parent.mkdir(parents=True)
        if os.name != "nt":
            python.symlink_to(sys.executable)
        else:
            python.touch()
        with patch.object(env, "probe", return_value="ready") as probe:
            result = env.discover("vtest", self.root)
        self.assertEqual(result["python"], str(python))
        self.assertEqual(result["source"], "plugin")
        self.assertEqual(probe.call_count, 1)

    def test_desktop_mac_and_installer_candidates_without_path(self):
        with patch.object(sys, "platform", "darwin"), patch.object(Path, "home", return_value=self.root), \
                patch.object(env, "os", SimpleNamespace(name="posix", environ=os.environ)):
            paths = set(env.candidates("vtest"))
        self.assertIn(("system", Path("/usr/local/bin/python3.13")), paths)
        self.assertIn(("installer", self.root / "Library/Application Support/PartMe/BlenderMCP/vtest/venv/bin/python"),
                      paths)

    def test_read_only_errors_and_manual_override(self):
        with patch.object(env.subprocess, "run") as run:
            missing = env.discover("x", self.root, preferred=str(self.root / "missing"))
            self.assertEqual(missing["code"], "missing_python")
            run.assert_not_called()
            for code in ("missing_sdk", "missing_runtime", "python_version", "sdk_version", "probe_failed"):
                run.return_value = subprocess.CompletedProcess([], 1, code, "")
                result = env.discover("x", self.root, preferred=sys.executable)
                self.assertEqual(result["code"], code)
            run.side_effect = subprocess.TimeoutExpired("python", 8)
            self.assertEqual(env.probe(Path(sys.executable), self.root), "probe_failed")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_repair_reuses_without_install_and_preserves_explicit_choice(self):
        self.prefs.mcp_python = sys.executable
        manager = RemoteListenerManager()
        with patch.object(env, "probe", return_value="ready"), patch.object(subprocess, "Popen") as spawn:
            self.assertEqual(manager.begin_repair(self.prefs)["state"], "ready")
            self.assertEqual(manager.selected_python, sys.executable)
            self.assertEqual(self.prefs.mcp_python, sys.executable)
            spawn.assert_not_called()

    def test_failed_repair_is_retryable_and_does_not_change_preferences(self):
        manager = RemoteListenerManager()
        self.prefs.mcp_python = "/missing"
        with patch.object(env, "candidates", return_value=[("system", Path(sys.executable))]), \
             patch.object(env, "probe", return_value="missing_sdk"), patch.object(subprocess, "Popen") as spawn:
            spawn.return_value.poll.return_value = None
            self.assertEqual(manager.begin_repair(self.prefs)["state"], "repairing")
            manager.begin_repair(self.prefs)
            self.assertEqual(spawn.call_count, 1)
            self.assertIsNotNone(manager.poll_repair(self.prefs))
            spawn.return_value.poll.return_value = 1
            self.assertIsNone(manager.poll_repair(self.prefs))
            self.assertEqual(manager.stdio_snapshot()["state"], "unavailable")
            self.assertEqual(self.prefs.mcp_python, "/missing")
            manager.begin_repair(self.prefs)
            self.assertEqual(spawn.call_count, 2)

    def test_no_python_gives_instruction_without_install(self):
        with patch.object(env, "candidates", return_value=[]), patch.object(subprocess, "Popen") as spawn:
            result = RemoteListenerManager().begin_repair(self.prefs)
            self.assertIn("3.11", result["message"])
            spawn.assert_not_called()

    def test_repair_failure_leaves_previous_selection(self):
        root = env.cache_root("vtest")
        root.mkdir(parents=True)
        marker = root / "sdk.json"
        marker.write_text("old")
        with patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(1, "venv")):
            with self.assertRaises(subprocess.CalledProcessError):
                env.install_sdk("vtest")
        self.assertEqual(marker.read_text(), "old")
        self.assertEqual(list(root.iterdir()), [marker])

    def test_stale_versioned_overrides_fall_back_and_recover_without_rewrites(self):
        python = env.venv_python(env.cache_root("0.4.2-rc.1") / "venv")
        entry = self.root / ".zcode/cli/plugins/cache/full-aigc-plugins/blender-design/0.14.1/scripts/blender_mcp_server.py"
        self.prefs.mcp_python, self.prefs.mcp_entrypoint = str(python), str(entry)
        manager = RemoteListenerManager()
        with patch.object(Path, "home", return_value=self.root), patch.object(env, "probe", return_value="ready"), \
                patch.object(env, "candidates", return_value=[("system", Path(sys.executable))]):
            manager.ensure_ready(self.prefs)
            self.assertEqual(manager.python_source, "system")
            manager.begin_repair(self.prefs)
            self.assertEqual((self.prefs.mcp_python, self.prefs.mcp_entrypoint), (str(python), str(entry)))
            for path in (python, entry):
                path.parent.mkdir(parents=True)
                path.touch()
            manager.ensure_ready(self.prefs)
            self.assertEqual(manager.selected_python, str(python))
            self.assertEqual(manager.python_source, "manual")
            python.unlink()
            entry.unlink()
            manager.ensure_ready(self.prefs)
            self.assertEqual(manager.python_source, "system")

    def test_managed_shapes_on_macos_include_previous_release_and_private_sdk(self):
        with patch.object(sys, "platform", "darwin"), patch.object(Path, "home", return_value=self.root), \
                patch.dict(os.environ, {"PARTME_BLENDER_MCP_CACHE": ""}):
            cache = self.root / "Library/Caches/PartMe/BlenderDesign/runtime/0.7.0-rc.2"
            installer = self.root / "Library/Application Support/PartMe/BlenderMCP/0.6.0"
            for folder in (cache / "venv", cache / "sdk-w6k7l8_s", installer / "venv"):
                self.assertTrue(env.stale_managed_python(env.venv_python(folder)))
            self.assertFalse(env.stale_managed_python(env.venv_python(installer / "sdk-qwerty")))
            self.assertFalse(env.stale_managed_python(cache / "venv/bin/other"))

    def test_missing_user_paths_even_when_similar_are_not_managed(self):
        with patch.object(Path, "home", return_value=self.root), patch.object(env, "probe", return_value="ready"):
            for path in ("runtime/custom/venv", "runtime/0.5.2/other", "private/runtime/0.5.2/venv"):
                self.prefs.mcp_python = str(env.venv_python(self.root / path))
                self.assertEqual(RemoteListenerManager().probe_stdio(self.prefs)["message"],
                                 env.MESSAGES["missing_python"])
            self.prefs.mcp_python = ""
            for version in ("mine", "0.2.0-extra/directory"):
                self.prefs.mcp_entrypoint = str(self.root / ".zcode/cli/plugins/cache/full-aigc-plugins"
                                                 / "blender-design" / version / "scripts/blender_mcp_server.py")
                self.assertEqual(RemoteListenerManager().probe_stdio(self.prefs)["message"],
                                 env.MESSAGES["missing_entrypoint"])

    def test_stale_entrypoint_does_not_claim_ready(self):
        self.prefs.mcp_entrypoint = str(self.root / "missing.py")
        with patch.object(env, "probe", return_value="ready"):
            state = RemoteListenerManager().probe_stdio(self.prefs)
        self.assertEqual(state["state"], "unavailable")
        self.assertIn("入口", state["message"])

    def test_version_summary_does_not_need_extra_probe(self):
        ready = subprocess.CompletedProcess([], 0, "ready 3.13.0 2.4.1\n", "")
        self.prefs.mcp_python = sys.executable
        manager = RemoteListenerManager()
        with patch.object(subprocess, "run", return_value=ready) as run:
            state = manager.probe_stdio(self.prefs)
        self.assertEqual(state["state"], "ready")
        self.assertEqual((manager.python_version, manager.sdk_version), ("3.13.0", "2.4.1"))
        self.assertEqual(run.call_count, 1)

    def test_private_dependencies_match_the_project(self):
        import tomllib
        manifest = Path(__file__).resolve().parents[1] / "pyproject.toml"
        requirements = tomllib.loads(manifest.read_text(encoding="utf-8"))["project"]["dependencies"]
        self.assertEqual(set(env.REQUIREMENTS), set(requirements))

    def test_managed_pointer_never_escapes_cache(self):
        root = env.cache_root("test")
        root.mkdir(parents=True)
        (root / "sdk.json").write_text('{"directory":"../../not-this-cache"}')
        self.assertFalse(any(name == "repair" for name, _ in env.candidates("test")))
