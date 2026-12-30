"""在隔离的 Blender 配置中从源码或解包后的加载项检验工程回滚。

blender -b --factory-startup --disable-autoexec --python-exit-code 1 --python tests/runtime/project_rollback_smoke.py -- src
前台去掉 -b，在 src 后追加 --foreground-check。进程应输出八行 ROLLBACK 和 PROJECT_ROLLBACK_OK。
"""

import hashlib
import os
import sys
import tempfile
import traceback
from pathlib import Path

import bpy

sys.path.insert(0, sys.argv[sys.argv.index("--") + 1])
from partme_blender_mcp.harness.main_thread import NextTick
from partme_blender_mcp.harness.snapshot import BlenderCheckpointStore
from partme_blender_mcp.harness.transaction import TransactionManager


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inspect():
    scene = bpy.context.scene
    data = bpy.data
    material = data.materials.get(("Unused", None))
    node = material.node_tree.nodes.get("Color") if material else None
    return {
        "identity": (data.filepath, data.is_saved, data.is_dirty),
        "frames": [(s.name, s.frame_current, s.frame_start, s.frame_end) for s in data.scenes],
        "scene": (scene.name, scene.camera.name, scene.render.filepath, scene["edited"]),
        "active": (bpy.context.view_layer.objects.active.name,
                   sorted(o.name for o in bpy.context.view_layer.objects if o.select_get())),
        "objects": [(o.name, list(o.location), o.get("tag")) for o in data.objects],
        "mesh": [list(v.co) for v in data.meshes["Cube"].vertices],
        "slots": [m.name for m in data.meshes["Cube"].materials],
        "materials": sorted((m.name, m.users, m.use_fake_user, m.library.filepath if m.library else "")
                            for m in data.materials),
        "properties": sorted(scene.keys()),
        "nodes": (list(node.outputs[0].default_value), material["tag"]) if node else None,
        "orphans": [sorted(getattr(data, name).keys()) for name in ("node_groups", "actions", "meshes", "collections")],
        "animation": data.objects["Cube"].animation_data.action.name,
        "image": list(data.images["Pixels"].pixels) if "Pixels" in data.images else None,
        "text": data.texts["Note"].as_string(),
    }


def check(root, saved, dirty):
    bpy.ops.wm.read_factory_settings(use_empty=False)
    path = root / "原始 工程.blend"
    backup = path.with_suffix(".blend1")
    if saved:
        assert bpy.ops.wm.save_as_mainfile(filepath=str(path), check_existing=False) == {"FINISHED"}
        backup.write_bytes(b"prior backup")
    yield  # 先处理创建或保存文件触发的通知
    data = bpy.data
    scene = bpy.context.scene
    scene.render.filepath = "//frames/"
    scene["edited"] = "before"
    scene.frame_set(17)
    data.scenes.new("Other").frame_set(88)
    cube = data.objects["Cube"]
    cube["tag"] = "user edit"
    cube.keyframe_insert("location", frame=17)
    data.texts.new("Note").write("pre-transaction")
    data.actions.new("UnusedAction")
    data.node_groups.new("UnusedNodes", "ShaderNodeTree")
    data.meshes.new("UnusedMesh")
    data.collections.new("UnusedCollection")
    library = root / "外部资源.blend"
    linked = data.materials.new("Unused")
    shared = data.materials.new("Shared")
    data.libraries.write(str(library), {linked, shared})
    data.materials.remove(linked)
    data.materials.remove(shared)
    with data.libraries.load(str(library), relative=saved, link=True) as (_, imported):
        imported.materials = ["Unused", "Shared"]
    data.meshes["Cube"].materials.append(imported.materials[1])
    mat = data.materials.new("Unused")
    mat["tag"] = "pre-existing"
    if not mat.node_tree:
        mat.use_nodes = True
    node = mat.node_tree.nodes.new("ShaderNodeRGB")
    node.name = "Color"
    node.outputs[0].default_value = (0.2, 0.3, 0.4, 1.0)
    data.materials.new("AlreadyFake").use_fake_user = True
    data.images.new("Pixels", 4, 4).pixels[0] = 0.37
    if dirty:
        with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
            bpy.ops.ed.undo_push(message="Existing user edit")

    autosave = Path(bpy.app.tempdir).parent / ((path.stem + "_" if saved else "") + f"{os.getpid()}_autosave.blend")
    assert not autosave.exists()
    autosave.write_bytes(b"existing user autosave")
    files = {p: digest(p) for p in (autosave, path, backup, library) if p.is_file()}
    before = inspect()
    assert before["identity"] == (str(path) if saved else "", saved, dirty)
    checkpoints = BlenderCheckpointStore(bpy, root / "checkpoints", wait_for_notifications=not bpy.app.background)
    tx = TransactionManager(capture=checkpoints.capture, restore=checkpoints.restore)
    try:
        tx.begin("first", scene_revision=0)
        assert before == inspect()
        tx.execute("first", lambda: data.objects["Cube"].__setitem__("tag", "committed"))
        tx.commit("first", scene_revision=1)
        expected = inspect()
        assert expected["materials"] == before["materials"]
        for mode in ("explicit", "automatic"):
            tx.begin(mode, scene_revision=1)
            assert inspect() == expected

            def edit(mode=mode):
                data.objects["Cube"]["tag"] = "revert me"
                with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
                    bpy.ops.ed.undo_push(message="intervening edit")
                data.meshes["Cube"].vertices[0].co.x = 123
                data.meshes["Cube"].materials.clear()
                data.materials.remove(data.materials["Unused", None])
                data.materials.new("Temporary").use_fake_user = True
                data.scenes["Other"].frame_set(3)
                data.images["Pixels"].pixels[0] = 0.95
                data.texts["Note"].clear()
                bpy.context.scene.frame_set(30)
                if mode == "automatic":
                    raise ValueError("revert")

            if mode == "automatic":
                try:
                    pending = tx.execute(mode, edit)
                    if isinstance(pending, NextTick):
                        assert tx.status(mode)["state"] == "restoring"
                        yield
                        pending.finish()
                except ValueError as error:
                    assert str(error) == "revert"
                else:
                    raise AssertionError("edit should have failed")
            else:
                tx.execute(mode, edit)
                pending = tx.rollback(mode)
                if isinstance(pending, NextTick):
                    assert tx.status(mode)["state"] == "restoring"
                    yield
                    pending.finish()
            yield  # 回执后再独立读取一次，防止前台重置 is_dirty
            now = inspect()
            changed = [k for k in expected if now[k] != expected[k]]
            print("ROLLBACK", saved, dirty, mode, tx.status(mode)["restoration"], "differences", changed, flush=True)
            assert not changed, {k: (expected[k], now[k]) for k in changed}
            assert tx.status(mode)["restoration"] == "confirmed"
            assert all(digest(p) == value for p, value in files.items())
    finally:
        if autosave.is_file() and autosave.read_bytes() == b"existing user autosave":
            autosave.unlink()


def cases():
    for named in (False, True):
        for modified in (False, True):
            with tempfile.TemporaryDirectory() as folder:
                yield from check(Path(folder), named, modified)
    print("PROJECT_ROLLBACK_OK", flush=True)


assert "--factory-startup" in sys.argv and not bpy.data.filepath
steps = cases()
if bpy.app.background:
    for _ in steps:
        pass
else:
    assert "--foreground-check" in sys.argv and os.environ.get("BLENDER_USER_CONFIG")
    assert Path(bpy.utils.user_resource("CONFIG")).resolve() == Path(os.environ["BLENDER_USER_CONFIG"]).resolve()

    def run_step():
        try:
            next(steps)
            return 0.1
        except StopIteration:
            pass
        except Exception:
            traceback.print_exc()
        bpy.context.preferences.use_preferences_save = False
        bpy.ops.wm.quit_blender()
        return None

    bpy.context.preferences.view.show_splash = False
    bpy.app.timers.register(run_step, first_interval=0.3, persistent=True)
