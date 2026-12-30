"""通过独立的像素缓冲区验证读写、回执以及失败保护。"""

import sys
import tempfile
import unittest
from array import array
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from partme_blender_mcp.harness.errors import HarnessError
from partme_blender_mcp.harness.generated_images import capture_images, restore_images, verify_images
from partme_blender_mcp.harness.snapshot import BlenderCheckpointStore
from partme_blender_mcp.harness.transaction import TransactionManager


class Pixels(array):
    def foreach_get(self, values):
        values[:] = self

    def foreach_set(self, values):
        self[:] = array("f", values)


def image():
    return SimpleNamespace(
        name="Texture", library=None, is_runtime_data=False, source="GENERATED", is_missing=False,
        size=(2, 1), channels=4, depth=128, is_float=True, alpha_mode="STRAIGHT", is_dirty=True,
        colorspace_settings=SimpleNamespace(name="Linear Rec.709"), update=Mock(), buffers_free=Mock(),
        pixels=Pixels("f", [-0.125, 1.8, 0.3, 0.0, 0.5, 0.6, 0.7, 1.0]))


class GeneratedImageTests(unittest.TestCase):
    def setUp(self):
        self.im = image()
        data = SimpleNamespace(images=[self.im], filepath="")
        self.data = data
        self.ed = SimpleNamespace(undo_push=Mock(return_value={"FINISHED"}), undo=Mock(return_value={"FINISHED"}))
        prefs = SimpleNamespace(edit=SimpleNamespace(use_global_undo=True))
        bpy = SimpleNamespace(data=data, context=SimpleNamespace(preferences=prefs),
                              ops=SimpleNamespace(wm=SimpleNamespace(), ed=self.ed))
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = BlenderCheckpointStore(bpy, Path(root.name))
        self.store.signature = lambda: "same project structure"

    def test_unreadable_and_incomplete_images_block_begin_before_undo(self):
        manager = TransactionManager(capture=self.store.capture, restore=self.store.restore)
        for size in ((2, 1), (1, 1), (0, 0)):
            with self.subTest(size=size):
                self.im.size = size
                self.im.pixels.foreach_get = Mock(side_effect=RuntimeError("no buffer"))
                with self.assertRaises(HarnessError) as failed:
                    manager.begin("draft", scene_revision=3)
                self.assertEqual(failed.exception.code, "CHECKPOINT_FAILED")
                self.ed.undo_push.assert_not_called()

    def test_capture_checks_that_checkpoint_itself_preserved_pixels(self):
        def push(message):
            self.im.pixels[-1] = 0.75
            return {"FINISHED"}

        self.ed.undo_push.side_effect = push
        with self.assertRaises(HarnessError) as failed:
            self.store.capture()
        self.assertEqual(failed.exception.code, "CHECKPOINT_FAILED")

    def test_undo_repairs_new_rna_buffer_and_rechecks_full_precision(self):
        original = self.im.pixels.tobytes()
        snapshot = self.store.capture()
        self.im.pixels[0] = 0
        reloaded = image()
        self.data.images = [reloaded]
        reloaded.pixels[-1] = 1.0000001192092896
        self.assertFalse(self.store._verify_restoration(snapshot))
        self.assertTrue(self.store.restore(snapshot))
        self.assertEqual(reloaded.pixels.tobytes(), original)
        reloaded.update.assert_called_once()
        self.im.update.assert_not_called()
        reloaded.is_dirty = False
        self.assertFalse(self.store._verify_restoration(snapshot))
        reloaded.is_dirty = True
        reloaded.pixels.foreach_get = Mock(side_effect=RuntimeError("lost"))
        self.assertFalse(self.store._verify_restoration(snapshot))

    def test_write_ignored_or_raised_cannot_confirm_rollback(self):
        for error in (None, RuntimeError("write failed")):
            with self.subTest(error=error):
                self.im.pixels[0] = -0.125
                manager = TransactionManager(capture=self.store.capture, restore=self.store.restore)
                manager.begin("edit", scene_revision=3)
                self.im.pixels[0] = 0
                self.im.pixels.foreach_set = Mock(side_effect=error)
                with self.assertRaises(HarnessError) as failed:
                    manager.rollback("edit")
                self.assertEqual(failed.exception.code, "ROLLBACK_FAILED")
                self.assertEqual(manager.status("edit")["restoration"], "failed")
                self.assertIn("snapshot", manager._transactions["edit"])
                self.assertNotIn("snapshot", manager.status("edit"))

    def test_ownership_layout_and_payload_must_match_before_write(self):
        snapshots = capture_images(self.data)
        for attr, value in (("source", "FILE"), ("library", SimpleNamespace(filepath="//other.blend")),
                            ("is_float", False), ("size", (1, 2)), ("depth", 96), ("alpha_mode", "NONE")):
            with self.subTest(attr=attr):
                other = image()
                other.pixels[0] = 0
                setattr(other, attr, value)
                self.data.images = [other]
                self.assertFalse(restore_images(self.data, snapshots))
                self.assertFalse(verify_images(self.data, snapshots))
                other.update.assert_not_called()
        self.data.images = []
        self.assertFalse(verify_images(self.data, snapshots))
        self.data.images = [self.im]
        key = ("Texture", None)
        snapshots[key] = replace(snapshots[key], digest=b"bad digest")
        self.assertFalse(restore_images(self.data, snapshots))
        self.im.update.assert_not_called()

    def test_linked_names_are_distinct_and_file_images_are_untouched(self):
        linked, external = image(), image()
        linked.library = SimpleNamespace(filepath="//shared.blend")
        external.source = "FILE"
        external.pixels.foreach_get = Mock(side_effect=AssertionError)
        self.data.images.extend([external, linked])
        snapshots = capture_images(self.data)
        self.assertEqual(len(snapshots), 2)
        self.assertTrue(restore_images(self.data, snapshots))
        self.im.update.assert_not_called()
        linked.pixels[-1] = 0.25
        self.assertFalse(restore_images(self.data, snapshots))
        self.assertFalse(verify_images(self.data, snapshots))
        self.assertEqual(linked.pixels[-1], 0.25)
        linked.update.assert_not_called()
        external.pixels.foreach_get.assert_not_called()

    def test_pristine_regeneration_must_match_without_marking_an_edit(self):
        self.im.is_dirty = False
        snapshot = self.store.capture()
        self.im.pixels[1] = 0
        self.assertFalse(self.store.restore(snapshot))
        self.im.buffers_free.assert_called_once()
        self.im.update.assert_not_called()
