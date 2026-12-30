## Why

从桌面打开 Blender 时 PATH 可能不包含终端中的 Python，已有 SDK 被忽略。面板显示服务就绪仍无法启动 MCP。

## What Changes

自动识别外部解释器并复用设计插件环境，提供检测、修复及复检。实际用同一 Blender 会话验证三种传输。

## Capabilities

### New Capabilities
- `mcp-python-environment` 管理 Add-on 的环境发现、修复和接入。

## Impact

改动 Blender 接入面板、子进程及其测试。设计插件分发与启动约束由 blender-design-plugin 仓同名变更管理。保留现有协议、鉴权与用户偏好。
