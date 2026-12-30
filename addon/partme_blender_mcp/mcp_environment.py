"""Blender Add-on 与设计插件共用的 Python 查找及只读探测（仅标准库）。"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

MESSAGES = {
    "ready": "",
    "missing_python": "未找到可用的 MCP Python，请安装 Python 3.11 至 3.13 后重新检测",
    "python_version": "Python 版本不兼容，需要 3.11 至 3.13",
    "missing_sdk": "MCP Python 未安装官方 MCP SDK，可一键修复",
    "sdk_version": "MCP Python 的官方 MCP SDK 版本不兼容，可一键修复",
    "missing_runtime": "缺少 PartMe MCP 运行时，请检查 Add-on 或服务入口",
    "probe_failed": "MCP Python 探测失败或超时，请重新检测",
    "missing_entrypoint": "MCP 服务入口不存在，请检查入口或一键修复",
    "install_failed": "未能建立专用环境，请检查网络、venv 和可用空间后重试",
}
# 与发布包 pyproject.toml 保持一致，供独立 Add-on 在没有现成环境时修复。
REQUIREMENTS = ("mcp>=2.2.0,<3", "tencentcloud-sdk-python-ai3d==3.1.57", "tencentcloud-sdk-python-common==3.1.57")


def cache_root(version: str) -> Path:
    if os.environ.get("PARTME_BLENDER_MCP_CACHE"):
        base = Path(os.environ["PARTME_BLENDER_MCP_CACHE"]).expanduser()
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Caches/PartMe/BlenderDesign"
    elif os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "PartMe/BlenderDesign"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "partme/blender-design"
    return base / "runtime" / version


def venv_python(directory: Path) -> Path:
    return directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _user_data() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support"
    elif os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    else:
        return Path.home() / ".local/share"


def _versioned(path: Path) -> bool:
    return bool(re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z._+-]+)?", path.name))


def stale_managed_python(path: Path) -> bool:
    """只识别安装器和本插件生成的完整路径，保留自定义路径和现存的虚拟环境链接。"""
    folder = path.parent.parent
    version = folder.parent
    if path != venv_python(folder) or not _versioned(version) or path.is_file():
        return False
    if version.parent == _user_data() / "PartMe/BlenderMCP":
        return folder.name == "venv"
    return version == cache_root(version.name) and bool(re.fullmatch(r"venv|sdk-[a-z0-9_]+", folder.name))


def stale_managed_entrypoint(path: Path) -> bool:
    version = path.parent.parent
    if path != version / "scripts/blender_mcp_server.py" or not _versioned(version) or path.is_file():
        return False
    home = Path.home()
    return any(version.parent == home / host / "plugins/cache/full-aigc-plugins/blender-design"
               for host in (".zcode/cli", ".codex", ".kimi"))


def candidates(version: str):
    """不扫描任意目录，不把虚拟环境符号链接解析为基础解释器。"""
    if os.environ.get("PARTME_BLENDER_MCP_PYTHON"):
        yield "environment", Path(os.environ["PARTME_BLENDER_MCP_PYTHON"]).expanduser()
    root = cache_root(version)
    yield "plugin", venv_python(root / "venv")
    try:
        record = json.loads((root / "sdk.json").read_text(encoding="utf-8"))
        name = record["directory"]
        if isinstance(name, str) and re.fullmatch(r"sdk-[a-z0-9_]+", name) and not (root / name).is_symlink():
            yield "plugin" if record.get("runtimeSha256") else "repair", venv_python(root / name)
    except (OSError, ValueError, TypeError, KeyError):
        pass
    data = _user_data()
    yield "installer", venv_python(data / "PartMe/BlenderMCP" / version / "venv")
    for minor in ("3.13", "3.12", "3.11"):
        if sys.platform == "darwin":
            for base in ("/opt/homebrew/bin", "/usr/local/bin", f"/Library/Frameworks/Python.framework/Versions/{minor}/bin"):
                yield "system", Path(base) / f"python{minor}"
        elif os.name == "nt":
            for base in (data / "Programs/Python", Path(os.environ.get("ProgramFiles", "C:/Program Files"))):
                yield "system", base / ("Python" + minor.replace(".", "")) / "python.exe"
        else:
            for base in ("/usr/local/bin", "/usr/bin", Path.home() / ".local/bin"):
                yield "system", Path(base) / f"python{minor}"
    for command in ("python3.13", "python3.12", "python3.11", "python3", "python"):
        found = shutil.which(command)
        if found and "WindowsApps" not in Path(found).parts:
            yield "path", Path(found)


_PROBE = """
import sys
def stop(reason):
    print(reason)
    sys.exit(1)
if not (3, 11) <= sys.version_info[:2] < (3, 14):
    stop("python_version")
import importlib.metadata as meta
from pathlib import Path
try:
    v = tuple(int(i) for i in meta.version("mcp").split(".")[:2])
    if sys.argv[1] == "plugin" and not (2, 2) <= v < (3, 0):
        stop("sdk_version")
    if not ((1, 0) <= v < (2, 0) or (2, 2) <= v < (3, 0)):
        stop("sdk_version")
    import mcp
    from mcp.server.sse import SseServerTransport
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
except meta.PackageNotFoundError:
    stop("missing_sdk")
except (ImportError, ValueError):
    stop("sdk_version")
try:
    import partme_blender_mcp
    if Path(partme_blender_mcp.__file__).resolve().parent != Path(sys.argv[2]).resolve() / "partme_blender_mcp":
        stop("missing_runtime")
    from partme_blender_mcp.harness.sdk_server import build_official_server
    from partme_blender_mcp.harness.mcp_adapter import McpAdapter
    build_official_server(None)
except ModuleNotFoundError as exc:
    stop("missing_runtime" if exc.name.startswith("partme_blender_mcp") else "sdk_version")
except (ImportError, TypeError, AttributeError):
    stop("sdk_version")
if sys.argv[1] == "plugin":
    try:
        if any(meta.version(name) != "3.1.57" for name in ("tencentcloud-sdk-python-ai3d","tencentcloud-sdk-python-common")):
            stop("missing_runtime")
    except meta.PackageNotFoundError:
        stop("missing_runtime")
print("ready", sys.version.split()[0], meta.version("mcp"))
"""


def child_env(package_root: Path) -> dict:
    env = dict(os.environ)
    for key in ("PYTHONHOME", "PARTME_BLENDER_REMOTE_TOKEN", "PYTHONOPTIMIZE"):
        env.pop(key, None)
    env.update(PYTHONPATH=str(package_root), PYTHONSAFEPATH="1", PYTHONDONTWRITEBYTECODE="1")
    return env


def probe(python: Path, package_root: Path, *, plugin=False, details=None) -> str:
    try:
        result = subprocess.run([str(python), "-B", "-c", _PROBE, "plugin" if plugin else "addon", str(package_root)],
                                env=child_env(package_root), capture_output=True, text=True, timeout=8, check=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        return "probe_failed"
    code, *versions = result.stdout.strip().split() or [""]
    if result.returncode == 0 and code == "ready":
        if details is not None and len(versions) == 2:
            details.update(pythonVersion=versions[0], sdkVersion=versions[1])
        return code
    if code in MESSAGES and code != "ready":
        return code
    if "No module named 'mcp'" in result.stderr:
        return "missing_sdk"
    return "probe_failed"


def discover(version: str, package_root: Path, *, preferred="", fallback=False, plugin=False, current="") -> dict:
    choices = [("manual", Path(preferred).expanduser())] if preferred else []
    if not preferred or fallback:
        choices.extend(candidates(version))
        if current:
            choices.append(("host", Path(current)))
    seen = set()
    failure = "missing_python"
    base = ""
    for source, path in choices:
        if not path.is_absolute() or path in seen or not path.is_file():
            continue
        seen.add(path)
        details = {}
        code = probe(path, package_root, plugin=plugin, details=details)
        if code == "ready":
            return dict(state="ready", code=code, python=str(path), source=source, **details)
        if not base and code in ("missing_sdk", "sdk_version", "missing_runtime"):
            base = str(path)
            failure = code
        elif failure == "missing_python":
            failure = code
    return dict(state="unavailable", code=failure, python="", source="", base=base)


def install_sdk(version: str, *, command=None, archive=None, digest=None):
    """每次在独立目录准备依赖，探测成功后才原子更新选择文件。"""
    root = cache_root(version)
    root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="sdk-", dir=root))
    marker = root / (folder.name + ".json")
    try:
        interpreter = command or [sys.executable]
        subprocess.run([*interpreter, "-I", "-m", "venv", str(folder)], timeout=120, check=True, stdout=sys.stderr)
        python = venv_python(folder)
        dependencies = [str(archive)] if archive else REQUIREMENTS
        subprocess.run([str(python), "-I", "-m", "pip", "install", "--disable-pip-version-check",
                        "--no-input", *dependencies], timeout=300, check=True, stdout=sys.stderr)
        package_root = archive / "src" if archive else Path(__file__).resolve().parents[1]
        if probe(python, package_root, plugin=True) != "ready":
            raise RuntimeError("environment verification failed")
        record = {"directory": folder.name}
        if digest:
            record["runtimeSha256"] = digest
        marker.write_text(json.dumps(record), encoding="utf-8")
        marker.replace(root / "sdk.json")
    except Exception:
        marker.unlink(missing_ok=True)
        shutil.rmtree(folder, ignore_errors=True)
        raise


if __name__ == "__main__":
    if len(sys.argv) != 2 or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-.][a-z0-9]+)*", sys.argv[1]):
        raise SystemExit(2)
    install_sdk(sys.argv[1])
