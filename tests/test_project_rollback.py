"""事务确认只能来自成功且已验证的恢复。"""

import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from partme_blender_mcp.harness.errors import HarnessError
from partme_blender_mcp.harness.main_thread import MainThreadExecutor, NextTick
from partme_blender_mcp.harness.session import HarnessSession
from partme_blender_mcp.harness.snapshot import BlenderCheckpointStore
from partme_blender_mcp.harness.transaction import TransactionManager


class ProjectRollbackTests(unittest.TestCase):
    def test_empty_library_does_not_mask_changed_path_or_missing_linked_data(self):
        with tempfile.TemporaryDirectory() as root:
            library = SimpleNamespace(name="Source", filepath="//source.blend", library=None, use_fake_user=False)
            linked = SimpleNamespace(name="Mesh", library=library, use_fake_user=False)
            data = SimpleNamespace(libraries=[library], materials=[], objects=[], scenes=[], filepath="",
                                   is_saved=False, is_dirty=False)
            layer = SimpleNamespace(name="ViewLayer", objects=MagicMock(active=None))
            context = SimpleNamespace(scene=SimpleNamespace(name_full="Scene"), view_layer=layer, mode="OBJECT")
            store = BlenderCheckpointStore(SimpleNamespace(data=data, context=context), Path(root))
            blocks = [("libraries", library), ("meshes", linked)]
            store._blocks = lambda: blocks
            record = {"signature": store.signature()}
            linked.is_missing = True
            self.assertFalse(store._verify_restoration(record))
            linked.is_missing = False
            blocks.pop()
            self.assertFalse(store._verify_restoration(record))
            empty = {"signature": store.signature()}
            library.filepath = "//other.blend"
            self.assertFalse(store._verify_restoration(empty))

    def test_library_write_failure_cleans_up_before_reporting_failure(self):
        with tempfile.TemporaryDirectory() as root:
            mesh = Mock()
            mesh.name = "Marker"
            data = SimpleNamespace(libraries=MagicMock(), meshes=Mock())
            data.meshes.new.return_value = mesh
            data.libraries.write.side_effect = OSError("full")
            store = BlenderCheckpointStore(SimpleNamespace(data=data), Path(root))
            with self.assertRaises(OSError):
                store._restore_empty_libraries([("Unused", "//file.blend", False, {})])
            data.meshes.remove.assert_called_once_with(mesh)
            data.libraries.load.assert_not_called()
            self.assertFalse(list(Path(root).iterdir()))

    def exercise(self, restore, implicit=False):
        tx = TransactionManager(capture=lambda: {"safe": True}, restore=restore)

        def dispatch(command, args):
            if args.get("fail"):
                raise HarnessError("EDIT_FAILED", "invalid edit")
            return {}

        session = HarnessSession("local", dispatch=dispatch, transactions=tx)
        calls = []

        def send(command, **args):
            calls.append(command)
            return session.handle({
                "sessionId": "local", "protocolVersion": "codex-blender/v1", "transactionId": "tx",
                "requestId": f"op-{len(calls)}", "command": command, "arguments": args,
                "expectedSceneRevision": session.scene_revision,
            })

        self.assertEqual(send("transaction.begin")["status"], "succeeded")
        self.assertEqual(send("object.rename")["sceneRevision"], 1)
        reply = send("object.rename", fail=True) if implicit else send("transaction.rollback")
        return reply, tx, session, send

    def test_unconfirmed_restore_never_reports_success_or_rewinds(self):
        def raised(_):
            raise RuntimeError("file unavailable")

        for implicit in (True, False):
            for restore in (lambda _: False, raised):
                with self.subTest(implicit=implicit, restore=restore):
                    reply, tx, session, send = self.exercise(restore, implicit)
                    self.assertEqual(reply["status"], "failed")
                    self.assertEqual(reply["error"]["code"], "ROLLBACK_FAILED")
                    self.assertEqual(reply["sceneRevision"], 1)
                    self.assertEqual(tx.status("tx")["restoration"], "failed")
                    self.assertTrue(session.needs_inspection)
                    self.assertEqual(send("transaction.commit")["error"]["code"], "REINSPECTION_REQUIRED")
                    self.assertEqual(send("scene.inspect")["status"], "succeeded")
                    self.assertEqual(send("transaction.commit")["status"], "failed")
                    self.assertEqual(session.scene_revision, 1)

    def test_confirmed_automatic_restore_preserves_edit_error(self):
        reply, tx, session, _ = self.exercise(lambda _: True, True)
        self.assertEqual(reply["error"]["code"], "EDIT_FAILED")
        self.assertEqual(session.scene_revision, 0)
        self.assertEqual(tx.status("tx")["restoration"], "confirmed")

    def test_cancelled_capture_restores_existing_autosave_and_fake_user(self):
        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            material = SimpleNamespace(name="Zero", users=0, use_fake_user=False, library=None)
            slot = base / f"model_{os.getpid()}_autosave.blend"
            slot.write_bytes(b"user autosave")

            def cancel():
                self.assertTrue(material.use_fake_user)
                slot.write_bytes(b"incomplete")
                return {"CANCELLED"}

            data = SimpleNamespace(filepath=str(base / "model.blend"), images=[], materials={("Zero", None): material})
            bpy = SimpleNamespace(data=data, app=SimpleNamespace(tempdir=str(base / "blender_session")),
                                  ops=SimpleNamespace(wm=SimpleNamespace(save_auto_save=cancel)))
            store = BlenderCheckpointStore(bpy, base / "checkpoints")
            store.signature = Mock(return_value="before")
            store._blocks = lambda: [("materials", material)]
            with self.assertRaisesRegex(HarnessError, "recovery file"):
                store.capture()
            self.assertFalse(material.use_fake_user)
            self.assertEqual(slot.read_bytes(), b"user autosave")
            self.assertFalse(list(store.checkpoint_dir.iterdir()))

    def test_wrong_digest_cancelled_load_and_mismatched_state_are_not_confirmed(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "checkpoint-test.blend"
            path.write_bytes(b"test")
            load = Mock(return_value={"CANCELLED"})
            bpy = SimpleNamespace(data=SimpleNamespace(filepath="user.blend", images=[]),
                                  ops=SimpleNamespace(wm=SimpleNamespace(recover_auto_save=load)))
            store = BlenderCheckpointStore(bpy, Path(root))
            store.signature = Mock(return_value="wrong material or path")
            record = dict(path=str(path), filepath="user.blend", signature="before", temporary=[], sha256="wrong", images={})
            self.assertFalse(store.restore(record))
            load.assert_not_called()
            record["sha256"] = store._digest(path)
            self.assertFalse(store.restore(record))
            load.assert_called_once_with(filepath=str(path), use_scripts=False)
            store.signature.assert_not_called()
            load.return_value = {"FINISHED"}
            self.assertFalse(store.restore(record))
            store.signature.assert_called_once()

    def test_unsafe_autosave_path_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            slot = base / f"{os.getpid()}_autosave.blend"
            slot.mkdir()
            bpy = SimpleNamespace(data=SimpleNamespace(filepath=""), app=SimpleNamespace(tempdir=str(base / "blender")))
            store = BlenderCheckpointStore(bpy, base / "checkpoints")
            with self.assertRaisesRegex(HarnessError, "unsafe"):
                store._save_recovery_file(base / "copy.blend")
            self.assertTrue(slot.is_dir())

    def test_legacy_undo_checks_original_state_before_undo_push(self):
        with tempfile.TemporaryDirectory() as root:
            data = SimpleNamespace(filepath="", is_dirty=False, images=[])

            def push(message):
                data.is_dirty = True
                return {"FINISHED"}

            ed = SimpleNamespace(undo_push=Mock(side_effect=push), undo=Mock(return_value={"FINISHED"}))
            prefs = SimpleNamespace(edit=SimpleNamespace(use_global_undo=True))
            bpy = SimpleNamespace(data=data, context=SimpleNamespace(preferences=prefs),
                                  ops=SimpleNamespace(wm=SimpleNamespace(), ed=ed))
            store = BlenderCheckpointStore(bpy, Path(root))
            store.signature = lambda: str(data.is_dirty)
            snapshot = store.capture()
            self.assertFalse(store.restore(snapshot))
            self.assertTrue(store.restore(store.capture()))

    def test_foreground_checks_before_reply_revision_and_replay(self):
        for implicit in (False, True):
            for verified in (False, True):
                with self.subTest(implicit=implicit, verified=verified):
                    verify = Mock(return_value=verified)
                    pending, tx, session, _ = self.exercise(lambda _, check=verify: NextTick(check), implicit)
                    self.assertIsInstance(pending, NextTick)
                    self.assertEqual(session.scene_revision, 1)
                    self.assertEqual(tx.status("tx")["state"], "restoring")
                    verify.assert_not_called()
                    response = pending.finish()
                    verify.assert_called_once()
                    self.assertEqual(response["sceneRevision"], 0 if verified else 1)
                    self.assertEqual(session.needs_inspection, not verified)
                    if verified and not implicit:
                        self.assertEqual(response["result"]["restoration"], "confirmed")
                    else:
                        self.assertEqual(response["error"]["code"], "EDIT_FAILED" if verified else "ROLLBACK_FAILED")
                    self.assertEqual(session.handle({"requestId": "op-3"}), response)

    def test_pixel_verification_controls_the_final_reply_and_replay(self):
        for implicit in (False, True):
            for verified in (False, True):
                with self.subTest(implicit=implicit, verified=verified):
                    verify = Mock(return_value=verified)
                    pending, tx, session, _ = self.exercise(lambda _, check=verify: NextTick(
                        lambda: NextTick(check)), implicit)
                    pending = pending.finish()
                    self.assertIsInstance(pending, NextTick)
                    self.assertEqual(tx.status("tx")["state"], "restoring")
                    self.assertEqual(session.scene_revision, 1)
                    verify.assert_not_called()
                    reply = pending.finish()
                    verify.assert_called_once()
                    self.assertEqual(reply["sceneRevision"], 0 if verified else 1)
                    self.assertEqual(session.needs_inspection, not verified)
                    expected = "confirmed" if verified else "failed"
                    self.assertEqual(tx.status("tx")["restoration"], expected)
                    if not verified:
                        self.assertEqual(reply["error"]["code"], "ROLLBACK_FAILED")
                    elif implicit:
                        self.assertEqual(reply["error"]["code"], "EDIT_FAILED")
                    self.assertEqual(session.handle({"requestId": "op-3"}), reply)

    @staticmethod
    def _observed_executor():
        executor = MainThreadExecutor()
        enqueued = Event()
        put = executor._queue.put

        def notify(item):
            put(item)
            enqueued.set()

        executor._queue.put = notify
        return executor, enqueued

    def test_next_tick_has_priority_and_defers_the_client_response(self):
        executor, enqueued = self._observed_executor()
        with ThreadPoolExecutor(max_workers=2) as pool:
            result = pool.submit(executor.submit, lambda: NextTick(lambda: "verified"), timeout=2)
            self.assertTrue(enqueued.wait(1))
            executor.pump()
            self.assertFalse(result.done())
            enqueued.clear()
            following = pool.submit(executor.submit, lambda: "next", timeout=2)
            self.assertTrue(enqueued.wait(1))
            executor.blender_timer_callback()
            self.assertEqual(result.result(timeout=1), "verified")
            self.assertFalse(following.done())
            executor.cancel_pending()
            with self.assertRaises(HarnessError):
                following.result(timeout=1)

    def test_client_timeout_does_not_abandon_a_loaded_file(self):
        executor, enqueued = self._observed_executor()
        verify = Mock(return_value=True)
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(executor.submit, lambda: NextTick(verify), timeout=0.2)
            self.assertTrue(enqueued.wait(1))
            executor.pump()
            with self.assertRaises(HarnessError):
                result.result(timeout=1)
            executor.pump()
            verify.assert_called_once()
            self.assertEqual(executor.pending_count, 0)

    def test_missing_checkpoint_never_loads_a_file(self):
        with tempfile.TemporaryDirectory() as root:
            store = BlenderCheckpointStore(SimpleNamespace(), Path(root))
            self.assertFalse(store.restore({"path": str(Path(root) / "missing.blend")}))


if __name__ == "__main__":
    unittest.main()
