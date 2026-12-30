## Purpose

在 Blender 内自动找到可用的 MCP 外部环境，提供明确诊断和安全的用户主动修复，保持三种传输可用。

## ADDED Requirements

### Requirement: 自动识别并复用
Add-on SHALL 自动检测 Python 3.11 到 3.13、官方 SDK 和自身运行时，识别插件缓存、平台安装器和系统常见位置，保留有效手动配置。

#### Scenario: 桌面启动
- **WHEN** 用户未填写解释器且 PATH 缺少 Python
- **THEN** 优先复用可用的版本化环境，也能发现常见安装位置，保持虚拟环境路径，不安装依赖

#### Scenario: 诊断与复检
- **WHEN** 候选路径不可用、版本不兼容、SDK 或运行时缺失
- **THEN** 诊断区分具体原因，可重新检测，不修改环境和用户偏好

### Requirement: 一键修复
Add-on MUST 仅在用户主动修复时补装所缺依赖，使用私有目录且不覆盖系统环境。

#### Scenario: 有环境或需新建
- **WHEN** 用户点击一键修复
- **THEN** 先复用有效环境，必要时异步建立私有环境，验证后才选用，失败可重试，未找到支持的 Python 时提供安装指引

### Requirement: 实际连接
Add-on SHALL 通过共同选中的 Python 支持 stdio、Streamable HTTP 与 SSE，并保留现有的鉴权和会话边界。

#### Scenario: 三种传输
- **WHEN** 同一真实 Blender 会话启用接入，且没有手填 Python
- **THEN** 三种协议均能初始化、列举并调用工具，验证连接状态、图像响应、鉴权拒绝及独立关闭
