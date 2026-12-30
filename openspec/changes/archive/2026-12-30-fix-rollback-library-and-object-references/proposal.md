# Proposal

## Why

Blender 重读检查点会省略追加素材留下的空 Library，并为对象分配新的 session_uid。前者使本来可恢复的工程被判为回滚失败，后者让只读查询取得的 objectId 在回滚后找不到原对象。

## What Changes

- 在检查点中保留空库的身份信息，恢复缺失记录并核验。真实链接和工程内容继续严格校验。
- 同一会话内，手动和失败自动回滚后继续接受事务开始前的临时 objectId。事务内新建的引用不能串到其他对象，查询不得写入用户工程。
- 同步 Blender Design 的加载项和运行时，使用真实 Codex 与 Blender 覆盖已保存及未命名工程。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `project-rollback` 补足空库与临时对象引用的恢复约定。

## Impact

影响 Blender MCP 检查点与对象定位、Blender Design 配套包及回归测试。沿用现有工具、事务回执和检查失败时禁止继续写入的规则。日常安装、市场发布和用户配置保持不变。
