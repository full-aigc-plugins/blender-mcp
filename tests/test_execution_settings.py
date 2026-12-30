"""执行设置与前台启动生命周期，独立于用户 Blender 配置。"""
import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from addon.partme_blender_mcp import execution_settings as settings


class SettingsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "partme_blender_mcp_settings.json"
        self.data = dict(output_root=str(self.root / "作品"), asset_root=str(self.root / "素材"),
                         execution_mode="review_only", asset_strategy="search_only", allow_proxies=True)

    def test_default_legacy_and_identical_save(self):
        with patch.object(Path, "home", return_value=self.root):
            initial = settings.load(self.path)
        self.assertEqual(initial.output_root, str(self.root / "blender/design-outputs"))
        self.assertEqual(initial.asset_root, str(self.root / "blender/assets"))
        self.assertEqual(list(self.root.iterdir()), [])
        self.path.write_text(json.dumps(self.data), encoding="utf-8")
        saved = settings.load(self.path, default_output_root=self.root / "ignored")
        self.assertEqual(vars(saved), self.data)
        with patch.object(settings.os, "replace", side_effect=AssertionError):
            saved.save(self.path)

    def test_invalid_existing_file_never_defaults_or_overwrites(self):
        for value in ["{", "null", "{}", *[json.dumps({**self.data, key: bad}) for key, bad in (
                ("output_root", "relative"), ("output_root", self.root.anchor), ("asset_root", "../assets"),
                ("execution_mode", "other"), ("asset_strategy", []), ("allow_proxies", "true"))]]:
            with self.subTest(value=value):
                self.path.write_text(value, encoding="utf-8")
                with self.assertRaises(ValueError):
                    settings.load(self.path)
                self.assertEqual(self.path.read_text(encoding="utf-8"), value)

    def test_atomic_failure_preserves_prior_and_removes_partial_file(self):
        self.path.write_text(json.dumps(self.data), encoding="utf-8")
        saved = settings.ExecutionSettings(**{**self.data, "asset_root": ""})
        with patch.object(settings.os, "replace", side_effect=OSError):
            with self.assertRaises(OSError):
                saved.save(self.path)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), self.data)
        self.assertEqual(list(self.root.iterdir()), [self.path])
        saved.save(self.path)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), vars(saved))

    def test_frontend_lifecycle(self):
        bpy = Mock()
        bpy.types = SimpleNamespace(Operator=object, AddonPreferences=object, Panel=object)
        bpy.app.background = False
        bpy.data.filepath = ""
        bpy.utils.user_resource.return_value = str(self.root)
        bpy.context.scene = SimpleNamespace()
        prefs = SimpleNamespace(auto_start_local=True)
        bpy.app.timers.is_registered.return_value = False
        bpy.ops.partme_blender.start_connector.return_value = {"FINISHED"}
        self.path.write_text(json.dumps(self.data), encoding="utf-8")
        name = "addon.partme_blender_mcp.panel"
        with patch.dict(sys.modules, {"bpy": bpy}):
            panel = importlib.import_module(name)
            with patch.object(panel, "_addon_preferences", return_value=prefs), patch.object(panel, "runtime") as rt:
                rt.is_running.return_value = False
                bpy.app.background = True
                panel.schedule_auto_start()
                bpy.app.timers.register.assert_not_called()
                bpy.app.background = False
                panel.schedule_auto_start()
                bpy.app.timers.register.assert_called_once()
                scene = bpy.context.scene
                bpy.context.scene = None
                self.assertIsNotNone(panel._auto_start_tick())
                for _ in range(8):
                    interval = panel._auto_start_tick()
                self.assertIsNone(interval)
                bpy.context.scene = scene
                prefs.auto_start_local = False
                panel.schedule_auto_start()
                self.assertIsNone(panel._auto_start_tick())
                self.assertEqual(scene.partme_blender_execution_mode, "review_only")
                prefs.auto_start_local = True
                panel.schedule_auto_start()
                op = panel.PARTMEBLENDER_OT_revoke()
                op.report = Mock()
                op.execute(bpy.context)
                self.assertIsNone(panel._auto_start_tick())
                for running, file in [(True, ""), (False, "other.blend")]:
                    rt.is_running.return_value = running
                    bpy.data.filepath = file
                    panel.schedule_auto_start()
                    self.assertIsNone(panel._auto_start_tick())
                bpy.data.filepath = ""
                self.path.write_text("{")
                panel.schedule_auto_start()
                self.assertIsNone(panel._auto_start_tick())
                self.assertTrue(panel._startup_error)
                bpy.ops.partme_blender.start_connector.assert_not_called()
                self.path.write_text(json.dumps(self.data), encoding="utf-8")
                panel.schedule_auto_start()
                self.assertIsNone(panel._auto_start_tick())
                self.assertIsNone(panel._auto_start_tick())
                bpy.ops.partme_blender.start_connector.assert_called_once()
