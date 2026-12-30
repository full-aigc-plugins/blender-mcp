# Proposal

## Why

Blender 读档后生成图像的缓冲区可能重新生成，单独依赖自动保存文件也可能改变通道值。当前检查只覆盖数据块名称等信息，即使像素已经改变，事务仍能获得 confirmed 回执。

## What Changes

- 按事务保存生成图像的完整像素和身份，回滚时修复可恢复的差异，逐图核对全部通道。
- 前台等待加载通知和写回完成后再独立回读。无法证实恢复时拒绝确认，保留现场和原有重新检查机制。
- 同步 Blender Design 的标准加载项、托管加载项、运行包和校验信息。通过真实 Codex 与 Blender 连续验证已保存和未命名工程。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `project-rollback` 增加生成图像恢复和回执条件。

## Impact

涉及 Blender MCP 检查点、主线程事务处理和配套包。保留现有工具、协议和旧工程状态保护。此次只构建和验证本地包，不发布或替换用户日常安装。
