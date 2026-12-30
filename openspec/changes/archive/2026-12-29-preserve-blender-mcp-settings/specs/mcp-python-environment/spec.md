## ADDED Requirements

### Requirement: 执行设置跨升级保留
Add-on SHALL 在 Blender 用户 CONFIG 中兼容读取 partme_blender_mcp_settings.json 的 output_root、asset_root、execution_mode、asset_strategy 和 allow_proxies。仅在执行设置成功应用或本地会话成功启动后持久化，不保存凭证或会话授权。

#### Scenario: 恢复并应用
- **WHEN** 用户从旧版本升级或保存并应用执行设置后再次启动
- **THEN** 恢复五项值，按需创建授权目录，执行策略与实际目录一致，相同内容不重写

#### Scenario: 无配置或损坏
- **WHEN** 首次使用，或已有配置不可解析、路径或枚举不合法
- **THEN** 无配置时使用用户目录下 blender/design-outputs 和 blender/assets，损坏时提示用户并保留原文件，禁止据此自动授权

### Requirement: 前台启动本地连接
Add-on MUST 在正常前台启动时延迟恢复设置并按偏好自动开启本地 MCP。自动启动默认开启，不安装依赖、不擅自开启远程监听，保留现有显式远程开关。

#### Scenario: 启动与停止
- **WHEN** 前台启动或设计插件已先连接，或用户关闭自动启动、撤销会话、切换文件或卸载插件
- **THEN** 本地服务至多启动一次，场景未就绪仅进行有限等待，已撤销的会话不会被定时器重新激活，后台进程不主动启动

### Requirement: 已失效的托管路径自动回退
Add-on SHALL 对已失效的版本化托管 Python 和设计插件服务脚本使用自动发现与内置入口，检测、重新检测、stdio 及两种远程传输使用同一生效路径，不改写原偏好。

#### Scenario: 旧缓存已清理
- **WHEN** 旧版 Blender Design 运行环境或 ZCode 等宿主的版本化设计插件入口已消失
- **THEN** 复用兼容环境或给出正常修复提示，监听命令不再引用失效文件

#### Scenario: 保留手动选择
- **WHEN** 指定了有效路径或缺失的是普通自定义路径
- **THEN** 有效路径优先，普通自定义路径缺失仍提示具体错误，不静默替换
