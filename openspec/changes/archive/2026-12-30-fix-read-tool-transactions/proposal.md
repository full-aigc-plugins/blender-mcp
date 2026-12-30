# Proposal

## Why

Codex 工具发现修复后，实际调用 UV、网格和对象只读检查仍得到 STALE_SCENE_REVISION 或 TRANSACTION_NOT_FOUND。注册表中有 14 个只读工具未纳入会话的免写事务清单，且部分查询可能为对象补写持久 ID。

## What Changes

- 逐项对齐已审查的只读检查与事务要求，允许正常活动会话按既有只读契约查询。
- 在会话中复用未标识对象的临时 ID，查询不改写工程。保持原有的审批、执行模式、暂停、撤销和写入门禁。

## Capabilities

### New Capabilities

- `read-tool-transactions` 约束只读工具的会话分发与对象标识行为。

### Modified Capabilities

无。

## Impact

本变更处理加载项的会话分发。关联 blender-design-plugin 的 fix-codex-tool-discovery，工具可见范围由该变更管理。
