"""在独立 Blender 进程中从缺少 SDK 的环境触发真实修复，会联网安装到临时目录。

用法: blender --background --factory-startup --python-exit-code 1 --python tests/runtime/mcp_environment_repair.py
      -- ADDON_ROOT PYTHON_3_11_TO_3_13
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import bpy


def main():
    addon_root, python = map(Path, sys.argv[sys.argv.index("--") + 1:])
    sys.path.insert(0, str(addon_root.resolve()))
    with tempfile.TemporaryDirectory(prefix="partme-sdk-test-") as temp, patch.dict(
            os.environ, {"PARTME_BLENDER_MCP_CACHE": temp, "PARTME_BLENDER_MCP_PYTHON": ""}):
        from partme_blender_mcp import mcp_environment as env
        from partme_blender_mcp import panel
        from partme_blender_mcp.remote import manager

        bare = Path(temp) / "bare"
        subprocess.run([str(python), "-I", "-m", "venv", "--without-pip", str(bare)], check=True)
        original = env.candidates

        def clean_candidates(version):
            # 只隔离候选范围。探测、操作符、pip、Blender 偏好和后续复检均使用真实实现。
            yield from ((source, path) for source, path in original(version) if source == "repair")
            yield "system", env.venv_python(bare)

        assert bpy.ops.preferences.addon_enable(module="partme_blender_mcp") == {"FINISHED"}
        try:
            prefs = bpy.context.preferences.addons["partme_blender_mcp"].preferences
            assert not prefs.mcp_python
            with patch.object(env, "candidates", clean_candidates):
                assert bpy.ops.partme_blender.refresh_access() == {"FINISHED"}
                before = manager().stdio_snapshot()
                assert before["state"] == "unavailable" and "SDK" in before["message"]
                assert bpy.ops.partme_blender.repair_environment() == {"FINISHED"}
                assert manager().stdio_snapshot()["state"] == "repairing"
                start = time.monotonic()
                while panel._poll_mcp_repair() is not None:
                    if time.monotonic() - start > 450:
                        raise TimeoutError("MCP environment repair did not finish")
                    time.sleep(0.25)
                current = manager().selected_python
                assert manager().stdio_snapshot()["state"] == "ready" and manager().python_source == "repair"
                assert bpy.ops.partme_blender.repair_environment() == {"FINISHED"}
                assert bpy.ops.partme_blender.refresh_access() == {"FINISHED"}
                assert not prefs.mcp_python and manager().selected_python == current
                assert env.probe(env.venv_python(bare), addon_root) == "missing_sdk"
                print("REPAIR_SMOKE=" + json.dumps({
                    "blender": bpy.app.version_string, "python": manager().python_version, "sdk": manager().sdk_version,
                    "before": before["state"], "after": manager().stdio_snapshot()["state"],
                    "reused": True, "baseUntouched": True, "manualPython": False,
                }))
        finally:
            bpy.ops.preferences.addon_disable(module="partme_blender_mcp")


if __name__ == "__main__":
    main()
