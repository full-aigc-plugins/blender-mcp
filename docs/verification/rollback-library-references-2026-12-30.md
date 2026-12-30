# 空 Library 与临时对象 ID 的回滚验证

2026-12-30 在 macOS 上验证了[工程回滚规格](../../openspec/specs/project-rollback/spec.md)。使用 Blender 5.2.1 LTS 前台进程和 Codex 桌面端内置 App Server 0.180.0-alpha.5.1。Blender Design 0.19.3 和 PartMe Blender MCP 0.7.0-rc.6 均为本地候选包。

## 问题复现

- 追加网格后，即便 Library 仍有用户计数或启用了伪用户，Blender 重读检查点时也可能省略没有链接数据的库。原校验因此返回恢复失败。
- 单独移除空库条件后，原校验可以通过，但只读查询返回的临时 ID 仍引用读档前的 `session_uid`。按原 ID 查询返回 `OBJECT_NOT_FOUND`。
- 另一次测试中，移走真正的外部网格文件后，Blender 仍保留名称和路径相同的网格，顶点数从 3 变为 0。原校验会误判成功。新校验同时比较数据块的 `is_missing` 标记。

## 真实 Codex 与 Blender

在独立的 Codex 配置目录中，从本地预览市场安装 `blender-design@full-aigc-plugins`，Codex 清单版本为 `0.19.3+codex.20261230`。系统 Python 的 MCP SDK 版本不兼容，测试进程复用了已有的 Python 3.13.0 与 MCP SDK 2.4.1 环境。Blender 从该插件缓存中的托管加载项启动，使用独立配置和临时工程。

每个工程启动新的 Codex 线程，通过 stdio 连接。先核对插件来源、运行版本、目标进程和 190 个工具，再通过 `mcpServer/tool/call` 查询、提交和回滚。每个工程调用 29 次，合计 116 次。

| 工程 | 事务前 Blender 修改标记 | 主动回滚 | 写入失败后自动回滚 | 对比差异 |
| --- | --- | --- | --- | --- |
| 已保存 | 有修改 | confirmed | confirmed | 0 |
| 已保存 | 无修改 | confirmed | confirmed | 0 |
| 未命名 | 有修改 | confirmed | confirmed | 0 |
| 未命名 | 无修改 | confirmed | confirmed | 0 |

1. 工程同时包含两条追加产生的空库和一个真实链接库。移走第一个追加源，保留第二个并记录文件摘要。两条空库的名称、相对或绝对路径、伪用户、用户数及自定义来源属性均恢复，已移走的文件未重建。
2. 先提交一次对象改名，保留持久 ID。通过只读查询取得摄像机的临时 ID，检查摄像机没有新增属性。后续两笔事务都直接使用同一个临时 ID 改名，同时改动已经提交的对象并创建材质。分别主动回滚和触发对象不存在错误，版本均从 4 恢复至 1，恢复记录为 `confirmed`。自动回滚保留原操作的 `OBJECT_NOT_FOUND` 错误。
3. 每次回滚后都先按原临时 ID 查询摄像机，再核对持久 ID。无须重新按名称查找。摄像机仍没有持久 ID 属性，先前提交的改名仍有效，临时材质消失。
4. 独立从 Blender 回读并比较事务前后的文件路径、保存和修改标记、场景和帧、对象和选择、几何、动画、像素、文本、未引用材质和节点等。已有工程、备份、自动保存、外部库和保留的追加源文件摘要一致。未命名工程保持空路径。

## 恢复失败保护

在另两个前台进程中，分别对已保存和未命名工程临时移走真实链接的网格源。两个工程都出现同名缺失占位符，均返回 `ROLLBACK_FAILED`。版本保持在写入后的 1，检查点保留，继续提交返回 `REINSPECTION_REQUIRED`。重新检查场景后，原事务返回 `TRANSACTION_INVALIDATED`，旧临时 ID 查询返回 `OBJECT_NOT_FOUND`。测试归还了临时移走的文件并复核摘要。

## 回归和包核对

- 使用解包后的加载项运行 [Blender 回归脚本](../../tests/runtime/project_rollback_smoke.py)。后台和前台各通过 8 个正常回滚用例和 1 个缺失链接拒绝用例，覆盖删除原对象、创建同名替代对象以及两个追加源都不可用的情形。
- Blender MCP 的 Ruff 检查及 293 项 Python 测试通过。Blender Design 的 Python 测试通过 662 项，macOS 跳过 1 项 Windows 命名管道测试。9 项 Node 测试和分发、运行时边界、只读技能锁校验通过。
- 构建产物、插件仓库及 Codex 安装缓存逐个比对 SHA-256。两个加载项和运行包内的 `identity.py`、`server.py`、`session.py`、`snapshot.py`、`version.py` 与源码一致。另核对四个正常用例的 Blender 实际加载目录，五个模块逐字节一致。

| 文件 | SHA-256 |
| --- | --- |
| 标准及托管 Add-on | `a7b4dd012cccf23e0fbe618873f84763a8aaaf0467ab455e4d4fc229e992bfdb` |
| Runtime | `4d82958970e37cc443c6a95b309f21c14990eff74369a9602ab54789b9a19525` |

临时 ID 仅在同一服务会话内、且回滚确认后可复用。此次验证采用 Codex 原生工具接口，未覆盖模型自然语言选工具、跨进程重启、旧版 Blender 或线上市场升级。日常配置和用户工程未参与测试。
