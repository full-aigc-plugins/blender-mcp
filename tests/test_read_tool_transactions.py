"""验证 MCP 目录、实际会话分发及只读对象标识的一致性。"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from partme_blender_mcp.harness.errors import HarnessError
from partme_blender_mcp.harness.execution_policy import ExecutionPolicy
from partme_blender_mcp.harness.identity import (
    OBJECT_ID_KEY, ObjectResolver, capture_references, object_references, restore_references,
)
from partme_blender_mcp.harness.mcp_adapter import build_tool_catalog
from partme_blender_mcp.harness.session import HarnessSession, QUERY_COMMANDS, READ_ONLY_COMMANDS
from partme_blender_mcp.harness.transaction import TransactionManager


class Objects(list):
    def get(self, name):
        return next((item for item in self if item.name == name), None)


class Mesh(dict):
    type = "MESH"
    library = None

    def __init__(self, name, uid):
        super().__init__()
        self.name = name
        self.session_uid = uid


class ReadToolTransactions(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.seq = 0
        self.objects = Objects([Mesh("Cube", 1)])
        self.bpy = SimpleNamespace(data=SimpleNamespace(objects=self.objects))
        self.tx = TransactionManager(capture=lambda: {}, restore=lambda _: None)
        self.session = HarnessSession("fixture", dispatch=self.dispatch, transactions=self.tx)

    def dispatch(self, command, args):
        self.calls.append(command)
        if args:
            resolver = ObjectResolver(self.bpy)
            obj = resolver.resolve(args)
            return {"result": resolver.receipt(obj)}
        return {"result": {}}

    def send(self, command, args=None, **envelope):
        self.seq += 1
        return self.session.handle({
            "sessionId": "fixture", "protocolVersion": "codex-blender/v1",
            "transactionId": "mcp-read", "requestId": f"check-{self.seq}",
            "command": command, "arguments": args or {}, **envelope,
        })

    def test_every_advertised_read_can_reach_dispatch_without_a_write_transaction(self):
        read = {t["_meta"]["codexBlenderCommand"] for t in build_tool_catalog()
                if t.get("_meta", {}).get("risk") == "read"}
        self.assertFalse(read - READ_ONLY_COMMANDS, sorted(read - READ_ONLY_COMMANDS))
        self.assertFalse(QUERY_COMMANDS - read)
        # 会话控制由 HarnessSession 直接处理，不经过命令注册表的 dispatch。
        queries = read - {"session.status", "session.pause", "session.set_progress"}
        for name in sorted(queries):
            with self.subTest(name=name):
                result = self.send(name)
                self.assertEqual(result["status"], "succeeded", result.get("error"))
                self.assertEqual(result["sceneRevision"], 0)
        self.assertEqual(self.calls, sorted(queries))
        self.assertEqual(self.send("session.status")["status"], "succeeded")
        self.assertEqual(self.send("session.set_progress", {"stage": "checking"})["status"], "succeeded")
        self.assertEqual(self.send("session.pause")["status"], "succeeded")
        self.assertTrue(self.session.paused)
        self.assertEqual(self.session.scene_revision, 1)

    def test_inspection_ids_work_across_tools_and_only_persist_on_write(self):
        first = self.send("object.describe", {"name": "Cube"})
        key = first["result"]["objectId"]
        self.assertRegex(key, r"^obj_[a-f0-9]{32}$")
        self.assertEqual(self.send("uv.inspect", {"objectId": key})["result"]["name"], "Cube")
        self.assertEqual(self.send("mesh.inspect", {"name": "Cube"})["result"]["objectId"], key)
        self.assertNotIn(OBJECT_ID_KEY, self.objects[0])
        self.assertEqual(self.session.scene_revision, 0)
        self.tx.begin("write", scene_revision=0)
        result = self.send("object.rename", {"objectId": key}, transactionId="write", expectedSceneRevision=0)
        self.assertEqual(result["sceneRevision"], 1)
        self.assertEqual(self.objects[0][OBJECT_ID_KEY], key)

    def test_references_do_not_cross_session_or_leak_from_failed_requests(self):
        key = self.send("mesh.inspect", {"name": "Cube"})["result"]["objectId"]
        self.session = HarnessSession("fixture", dispatch=self.dispatch, transactions=self.tx)
        result = self.send("uv.inspect", {"objectId": key})
        self.assertEqual(result["error"]["code"], "OBJECT_NOT_FOUND")
        with self.assertRaises(HarnessError):
            ObjectResolver(self.bpy).resolve({"objectId": key})
        self.assertNotIn(OBJECT_ID_KEY, self.objects[0])

    def test_rollback_rebinds_only_preexisting_references_in_the_right_library(self):
        refs = {}
        linked = Mesh("Cube", 2)
        linked.library = SimpleNamespace(filepath="//external.blend")
        self.objects.append(linked)
        resolver = ObjectResolver(self.bpy)
        with object_references(refs, inspecting=True):
            local_id, linked_id = (resolver.ensure_id(o) for o in self.objects)
            saved = capture_references(self.objects, refs)
            transient = resolver.ensure_id(Mesh("Discard", 3))
            restored = Mesh("Cube", 4)
            restored.library = linked.library
            self.objects[:] = [restored, Mesh("Cube", 3)]
            self.assertTrue(restore_references(self.objects, saved, refs))
            self.assertIs(resolver.resolve({"objectId": local_id}), self.objects[1])
            self.assertIs(resolver.resolve({"objectId": linked_id}), restored)
            with self.assertRaises(HarnessError):
                resolver.resolve({"objectId": transient})
            self.assertFalse(any(OBJECT_ID_KEY in o for o in self.objects))

    def test_reference_rebinding_rejects_ambiguous_or_changed_owners_atomically(self):
        refs = {}
        with object_references(refs, inspecting=True):
            key = ObjectResolver(self.bpy).ensure_id(self.objects[0])
        saved = capture_references(self.objects, refs)
        other = Mesh("Other", 5)
        other[OBJECT_ID_KEY] = key
        changed = Mesh("Cube", 6)
        changed[OBJECT_ID_KEY] = "obj_replaced"
        before = refs.copy()
        for candidates in ([], [changed], [Mesh("Cube", 4), Mesh("Cube", 7)], [Mesh("Cube", 4), other]):
            self.assertFalse(restore_references(candidates, saved, refs))
            self.assertEqual(refs, before)

    def test_duplicate_persistent_ids_are_not_rewritten_by_inspection(self):
        key = "obj_" + "1" * 32
        self.objects.append(Mesh("Other", 2))
        for obj in self.objects:
            obj[OBJECT_ID_KEY] = key
        self.assertEqual(self.send("mesh.inspect", {"objectId": key})["result"]["name"], "Cube")
        other = self.send("uv.inspect", {"name": "Other"})["result"]["objectId"]
        self.assertNotEqual(other, key)
        self.assertEqual(self.send("mesh.inspect", {"objectId": other})["result"]["name"], "Other")
        self.assertEqual([obj[OBJECT_ID_KEY] for obj in self.objects], [key, key])

    def test_external_reidentification_expires_the_temporary_reference(self):
        temporary = self.send("mesh.inspect", {"name": "Cube"})["result"]["objectId"]
        permanent = "obj_" + "2" * 32
        self.objects[0][OBJECT_ID_KEY] = permanent
        self.assertEqual(self.send("uv.inspect", {"objectId": temporary})["error"]["code"],
                         "OBJECT_NOT_FOUND")
        self.assertEqual(self.send("uv.inspect", {"name": "Cube"})["result"]["objectId"], permanent)

    def test_write_approval_pause_and_policy_guards_are_unchanged(self):
        self.assertEqual(self.send("object.rename")["error"]["code"], "STALE_SCENE_REVISION")
        self.assertEqual(self.send("object.rename", expectedSceneRevision=0)["error"]["code"],
                         "TRANSACTION_NOT_FOUND")
        self.assertEqual(self.send("object.delete", expectedSceneRevision=0)["error"]["code"],
                         "AUTHORIZATION_REQUIRED")
        self.assertEqual(self.send("unknown.inspect")["error"]["code"], "STALE_SCENE_REVISION")
        self.session.execution_policy = ExecutionPolicy.review_only()
        self.assertEqual(self.send("uv.inspect")["error"]["code"], "READ_ONLY_POLICY")
        self.session.execution_policy = ExecutionPolicy.interactive()
        self.session.pause()
        self.assertEqual(self.send("mesh.inspect")["error"]["code"], "SESSION_PAUSED")
        self.session.revoke()
        self.assertEqual(self.send("uv.inspect")["error"]["code"], "SESSION_REVOKED")
        self.assertFalse(self.calls)
