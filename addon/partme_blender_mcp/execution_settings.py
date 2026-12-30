"""兼容旧版 Blender CONFIG。只保留执行设置，不存储会话、授权或凭证。"""
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import tempfile

if __package__ == "addon.partme_blender_mcp":
    from src.partme_blender_mcp.harness.execution_policy import ExecutionPolicy
else:
    from .harness.execution_policy import ExecutionPolicy


FILENAME = "partme_blender_mcp_settings.json"


@dataclass(frozen=True)
class ExecutionSettings:
    output_root: str
    asset_root: str
    execution_mode: str
    asset_strategy: str
    allow_proxies: bool

    def __post_init__(self):
        roots = (self.output_root,) if self.asset_root == "" else (self.output_root, self.asset_root)
        for value in roots:
            if not isinstance(value, str) or not Path(value).is_absolute() or value.startswith("//"):
                raise ValueError("请选择绝对目录")
            path = Path(value).resolve()
            if path == Path(path.anchor) or (path.exists() and not path.is_dir()):
                raise ValueError("请选择有效的非根目录")
        if not isinstance(self.asset_strategy, str):
            raise ValueError("无效的素材策略")
        self.policy()

    def policy(self):
        return ExecutionPolicy.from_dict({
            "mode": self.execution_mode, "approvedOutputRoot": str(Path(self.output_root).resolve()),
            "allowDesignedProxies": self.allow_proxies, "assetStrategy": self.asset_strategy,
        })

    def prepare_directories(self):
        output = Path(self.output_root).resolve()
        assets = [Path(self.asset_root).resolve()] if self.asset_root else []
        for path in (output, *assets):
            path.mkdir(parents=True, exist_ok=True)
        return output, assets

    def save(self, path: Path):
        if path.exists() and load(path) == self:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            pending = Path(tmp.name)
        try:
            pending.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(pending, path)
        finally:
            pending.unlink(missing_ok=True)


def load(path: Path, *, default_output_root=None) -> ExecutionSettings:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        base = Path.home() / "blender"
        return ExecutionSettings(str(default_output_root or base / "design-outputs"), str(base / "assets"),
                                 "auto_with_budget", "auto_search_generate", False)
    try:
        return ExecutionSettings(**json.loads(raw))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"请检查 {FILENAME} 中的目录和执行设置") from exc
