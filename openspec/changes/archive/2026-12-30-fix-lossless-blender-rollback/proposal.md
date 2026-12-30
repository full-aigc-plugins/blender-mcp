# Proposal

## Why

当前回滚重开普通副本。未使用材质会被丢弃，工程的保存目标会变成临时检查点。旧校验只看少数对象字段，即使恢复失败也可能报告成功并回退版本。

## What Changes

- 事务开始时保留整份内存工程、未引用数据块、工程路径和未保存状态。
- 显式回滚和写入异常自动回滚使用同一恢复与核验过程。失败时保留诊断依据并阻止误报成功。
- 同步 Blender Design 内的加载项、运行包和版本校验，用真实 Codex 在两种 Blender 工程中回读。

## Capabilities

### New Capabilities
- `project-rollback` 负责事务起点的 Blender 工程恢复以及失败时的可观察行为。

### Modified Capabilities

无。

## Impact

涉及 Blender Harness、会话错误响应、发行构建与 blender-design-plugin 的锁定配套包。沿用现有 MCP 工具名称、权限和参数。用户日常配置及当前工程不参与写入测试。
