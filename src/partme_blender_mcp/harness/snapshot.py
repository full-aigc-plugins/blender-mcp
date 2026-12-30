"""Blender 工程检查点。仅在工程身份和数据均通过核验时确认回滚。"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import tempfile
from pathlib import Path

from .errors import HarnessError
from .generated_images import capture_images, restore_images, verify_images
from .identity import capture_references, restore_references, stored_object_id
from .main_thread import NextTick


class BlenderCheckpointStore:
    def __init__(self, bpy_module, checkpoint_dir: Path, *, wait_for_notifications=False):
        self.bpy = bpy_module
        self.wait_for_notifications = wait_for_notifications
        self.object_references = {}
        self.checkpoint_dir = Path(checkpoint_dir)
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)

    def _blocks(self):
        # all_ids 是其他集合的汇总视图。运行时 ID（如评估副本）不属于工程。
        data = self.bpy.data
        for prop in data.bl_rna.properties:
            if prop.type == "COLLECTION" and prop.identifier != "all_ids":
                for block in getattr(data, prop.identifier):
                    if not getattr(block, "is_runtime_data", False):
                        yield prop.identifier, block

    def signature(self) -> str:
        data = self.bpy.data
        context = self.bpy.context
        # 链接读取失败时 Blender 可能保留同名、同路径的占位数据块。
        blocks = sorted(
            (kind, item.name, item.library.filepath if item.library else "", item.use_fake_user,
             getattr(item, "is_missing", False))
            for kind, item in self._blocks()
        )
        materials = sorted(
            (m.name_full, m.users, self._vector(m.diffuse_color),
             sorted((n.name, n.bl_idname) for n in m.node_tree.nodes) if m.node_tree else [])
            for m in data.materials
        )
        objects = sorted(
            (o.name_full, o.type, self._vector(o.location), self._vector(o.rotation_euler),
             self._vector(o.scale), getattr(o.data, "name_full", None),
             [getattr(slot.material, "name_full", None) for slot in o.material_slots],
             stored_object_id(o))
            for o in data.objects
        )
        scenes = sorted(
            (s.name_full, s.frame_start, s.frame_end, s.frame_current, s.frame_subframe,
             getattr(s.camera, "name_full", None), s.render.filepath, sorted(o.name_full for o in s.objects))
            for s in data.scenes
        )
        return json.dumps({
            "filepath": data.filepath, "saved": data.is_saved, "dirty": data.is_dirty,
            "blocks": blocks, "materials": materials, "objects": objects, "scenes": scenes,
            "libraries": sorted((lib.name, lib.filepath) for lib in data.libraries),
            "scene": context.scene.name_full, "layer": context.view_layer.name, "mode": context.mode,
            "active": getattr(context.view_layer.objects.active, "name_full", None),
            "selection": sorted(o.name_full for o in context.view_layer.objects if o.select_get()),
        }, sort_keys=True, separators=(",", ":"))

    @staticmethod
    def _digest(path):
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    def _save_recovery_file(self, destination):
        # Blender 的恢复写入携带原始路径以及未保存的图像。操作符只允许写进程专用的固定位置。
        source = self.bpy.data.filepath
        stem = Path(source).name[:-6] + "_" if source else ""
        base = Path(self.bpy.app.tempdir).parent
        slot = base / f"{stem}{os.getpid()}_autosave.blend"
        if (not base.is_absolute() or slot.is_symlink() or (slot.exists() and not slot.is_file())
                or os.path.lexists(str(slot) + "@") or (source and Path(source) == slot)):
            raise HarnessError("CHECKPOINT_FAILED", "unsafe Blender autosave location")
        # 暂存已有自动保存并在任何出口原样归还。检查点可能位于另一个卷。
        previous = None
        if slot.exists():
            previous = base / (".partme-" + secrets.token_hex(16) + ".blend")
            slot.rename(previous)
        try:
            result = self.bpy.ops.wm.save_auto_save()
            if result != {"FINISHED"} or slot.is_symlink() or not slot.is_file() or not slot.stat().st_size:
                raise HarnessError("CHECKPOINT_FAILED", "Blender did not write a recovery file")
            with slot.open("rb") as src, destination.open("xb") as dst:
                shutil.copyfileobj(src, dst)
        finally:
            if previous is not None:
                previous.replace(slot)
            else:
                slot.unlink(missing_ok=True)

    def capture(self) -> dict:
        bpy = self.bpy
        bindings = capture_references(bpy.data.objects, self.object_references) if self.object_references else {}
        images = capture_images(bpy.data)
        if "save_auto_save" not in dir(bpy.ops.wm):
            snapshot = self._capture_undo()
            if not verify_images(bpy.data, images):
                raise HarnessError("CHECKPOINT_FAILED", "undo checkpoint changed generated images")
            return {**snapshot, "bindings": bindings, "images": images}
        signature = self.signature()
        path = self.checkpoint_dir / ("checkpoint-" + secrets.token_hex(12) + ".blend")
        try:
            # 先收集，避免处理期间 ID 用户数变化。已有伪用户、链接库及运行时数据不改动。
            temporary, linked, empty_libraries = [], [], []
            for kind, block in self._blocks():
                if kind == "libraries":
                    # 追加资源会留下没有链接 ID 的库，用户计数和伪用户均不能让它随文件保存。
                    if not (block.users_id or block.parent or block.packed_file or block.is_missing):
                        properties = self._library_properties(block)
                        empty_libraries.append((block.name, block.filepath, block.use_fake_user, properties))
                    continue
                if block.users or block.use_fake_user:
                    continue
                if block.library:
                    linked.append(block)
                else:
                    temporary.append((kind, block.name))
            protected = []
            reference = None
            try:
                if linked:
                    # 链接数据的伪用户由源库决定。仅在本地场景保存一个临时 ID 引用组。
                    owner = next((s for s in bpy.data.scenes if not s.library and not s.override_library), None)
                    key = "_partme_checkpoint_" + secrets.token_hex(12)
                    if owner is None or key in owner:
                        raise HarnessError("CHECKPOINT_FAILED", "no local scene to protect linked data")
                    reference = (owner.name, key)
                    owner[key] = {str(i): block for i, block in enumerate(linked)}
                for kind, name in temporary:
                    block = getattr(bpy.data, kind)[name, None]
                    block.use_fake_user = True
                    protected.append((kind, name))
                    if not block.use_fake_user:
                        raise HarnessError("CHECKPOINT_FAILED", "cannot protect an unreferenced data block")
                self._save_recovery_file(path)
            finally:
                self._clear_temporary_users(protected, reference)
            if self.signature() != signature or not verify_images(bpy.data, images):
                raise HarnessError("CHECKPOINT_FAILED", "capturing the checkpoint changed the project")
            return {"path": str(path), "signature": signature, "sha256": self._digest(path),
                    "filepath": bpy.data.filepath, "dirty": bpy.data.is_dirty,
                    "temporary": temporary, "reference": reference,
                    "empty_libraries": empty_libraries, "bindings": bindings, "images": images}
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    @staticmethod
    def _library_properties(library):
        # IDProperty 的数组和组不能在读档后继续引用原来的内存。
        values = {}
        for key, value in library.items():
            if hasattr(value, "to_dict"):
                value = value.to_dict()
            elif hasattr(value, "to_list"):
                value = value.to_list()
            values[key] = value
        return values

    def _restore_empty_libraries(self, records):
        data = self.bpy.data
        missing = [record for record in records if record[0] not in data.libraries]
        if not missing:
            return
        # Blender 没有 libraries.new()。只链接本次生成的空网格，绝不加载记录指向的外部文件。
        with tempfile.TemporaryDirectory(dir=self.checkpoint_dir) as folder:
            source = str(Path(folder) / "empty.blend")
            mesh = data.meshes.new("PartMe-" + secrets.token_hex(12))
            try:
                marker = mesh.name
                data.libraries.write(source, {mesh})
            finally:
                data.meshes.remove(mesh)
            for name, filepath, fake_user, properties in missing:
                with data.libraries.load(source, link=True) as (_, imported):
                    imported.meshes = [marker]
                linked = imported.meshes[0]
                if linked is None:
                    raise HarnessError("ROLLBACK_FAILED", "could not recreate an empty library")
                library = linked.library
                data.meshes.remove(linked)
                library.filepath = filepath
                library.name = name
                library.use_fake_user = fake_user
                for key, value in properties.items():
                    library[key] = value

    def _clear_temporary_users(self, temporary, reference):
        # 一项清理失败时仍应尽量归还其他数据块的原状态。
        failed = False
        if reference:
            name, key = reference
            try:
                del self.bpy.data.scenes[name, None][key]
            except (KeyError, ReferenceError, RuntimeError, TypeError):
                failed = True
        for kind, name in temporary:
            try:
                getattr(self.bpy.data, kind)[name, None].use_fake_user = False
            except (KeyError, ReferenceError, RuntimeError, TypeError):
                failed = True
        if failed:
            raise HarnessError("ROLLBACK_FAILED", "could not restore temporary project references")

    def _capture_undo(self):
        # 较旧的 Blender 没有手动触发自动保存的入口。只允许回到相邻的原生撤销步骤。
        bpy = self.bpy
        signature = self.signature()
        if (not bpy.context.preferences.edit.use_global_undo or not bpy.ops.ed.undo_push.poll()
                or bpy.ops.ed.undo_push(message="PartMe transaction") != {"FINISHED"}):
            raise HarnessError("CHECKPOINT_FAILED", "Blender cannot create an undo checkpoint")
        return {"undo": True, "signature": signature, "filepath": bpy.data.filepath}

    def _verify_after_load(self, snapshot):
        # 前台处理 ND_FILEREAD 时把当前工程标记为已保存。等通知生效后再恢复原来的修改标记。
        bpy = self.bpy
        if snapshot["dirty"] and not bpy.data.is_dirty and bpy.data.filepath == snapshot["filepath"]:
            with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
                if bpy.ops.ed.undo_push(message="PartMe restored edits") != {"FINISHED"}:
                    return False
        return self._restore_images(snapshot)

    def _restore_images(self, snapshot):
        if not restore_images(self.bpy.data, snapshot["images"]):
            return False
        if snapshot["images"] and self.wait_for_notifications:
            # 给 Blender 一轮处理图像更新的时间，之后的核验只读，不再尝试修复。
            return NextTick(lambda: self._verify_restoration(snapshot))
        return self._verify_restoration(snapshot)

    def _verify_restoration(self, snapshot):
        if self.signature() != snapshot["signature"]:
            return False
        for name, _, _, properties in snapshot.get("empty_libraries", ()):
            library = self.bpy.data.libraries[name]
            if library.users_id or self._library_properties(library) != properties:
                return False
        if not verify_images(self.bpy.data, snapshot["images"]):
            return False
        bindings = snapshot.get("bindings", {})
        if not bindings and not self.object_references:
            return True
        return restore_references(self.bpy.data.objects, bindings, self.object_references)

    def restore(self, snapshot: dict) -> bool | NextTick:
        bpy = self.bpy
        if snapshot.get("undo"):
            if bpy.data.filepath != snapshot["filepath"]:
                return False
            if bpy.ops.ed.undo_push(message="PartMe rollback") != {"FINISHED"}:
                return False
            return bpy.ops.ed.undo() == {"FINISHED"} and self._restore_images(snapshot)

        path = Path(snapshot["path"])
        if (path.parent != self.checkpoint_dir or path.is_symlink() or not path.is_file()
                or self._digest(path) != snapshot.get("sha256")):
            return False
        if bpy.data.filepath != snapshot["filepath"]:
            return False
        if snapshot["filepath"]:
            result = bpy.ops.wm.recover_auto_save(filepath=str(path), use_scripts=False)
        else:
            # 恢复空路径时 recover_auto_save 会把检查点路径当作文件名。启动文件加载保留未命名状态。
            result = bpy.ops.wm.read_homefile(filepath=str(path), load_ui=True, use_splash=False,
                                              use_factory_startup=False)
        if result != {"FINISHED"}:
            return False
        self._clear_temporary_users(snapshot["temporary"], snapshot.get("reference"))
        if snapshot.get("empty_libraries"):
            self._restore_empty_libraries(snapshot["empty_libraries"])
        if self.wait_for_notifications:
            return NextTick(lambda: self._verify_after_load(snapshot))
        return self._restore_images(snapshot)

    @staticmethod
    def _vector(value):
        return [round(float(component), 9) for component in value]
