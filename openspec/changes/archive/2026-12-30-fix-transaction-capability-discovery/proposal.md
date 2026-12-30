# Proposal

## Why

真实 Codex 连接 Blender 时，已发现的 blender_transaction_begin 被拒绝并返回 ADDON_RUNTIME_CAPABILITY_MISMATCH。会话负责执行事务，连接描述文件却只声明注册表中的命令，导致后续写入无法进入事务。

## What Changes

为已启用事务管理器的会话统一声明开始、提交、回滚三条控制命令，在启动和重新配置后都覆盖完整的公开命令。保留原有命令门禁和不可用能力的拒绝行为。

## Capabilities

### New Capabilities

- `transaction-capability-discovery` 管理 Blender 加载项的事务握手信息。

### Modified Capabilities

无。

## Impact

影响加载项的会话能力清单与控制命令映射。关联 fix-codex-tool-discovery 和 fix-read-tool-transactions。保持已发布的工具名、输入参数和插件运行时包不变。
