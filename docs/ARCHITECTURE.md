# itpeasy 架构边界与设计说明（v0.7.0）

> 权威现状摘要见 [`STATUS.md`](STATUS.md)，版本与控件兼容矩阵见 [`COMPATIBILITY.md`](COMPATIBILITY.md)，变更记录见 [`../CHANGELOG.md`](../CHANGELOG.md)。

## 1. 核心架构原则

**一份 Canonical DSL + 共享应用服务层 + 双执行后端（离线文件 / 在线剪贴板）+ 客户端无关传输层。**

- **DSL 层与协议解耦**：`ScreenSpec` / `ProjectSpec` 描述工业 HMI 的画面、控件、事件、PLC 连接、变量、报警、图片资产与子系统意图，不耦合 Qt 4.8.6 字节布局或 SQLite 表结构。
- **双后端各司其职、显式声明能力差异**：离线 `.hmiproj` 文件后端与在线 Qt 剪贴板/桌面桥后端共享 DSL 模型、30 类语义动作 codec 与能力检查，但**绝不共享落盘/粘贴实现**，也绝不把后端限制伪装成 DSL 非法。
- **客户端无关**：对外唯一产品形态为标准 **MCP Server（27 Tools + 4 Resources）+ 通用 Agent Skill**，不绑定任何特定 AI 宿主客户端（适用于 Cursor、Claude Code、Claude Desktop、OpenCode、Antigravity 等）。

## 2. 分层结构与依赖方向

```text
                AI 客户端（Cursor / Claude Code / OpenCode / Antigravity / 任意 MCP 宿主）
                                              │
                         mcp_server/（Stdio MCP） · bridge/（HTTP/MCP + HUD） · cli.py
                                              │
                                  src/itpeasy/app/（统一应用服务与路由门禁）
                   ┌──────────────────────────┼──────────────────────────┐
                   │                          │                          │
            importers/                     dsl/                backend/capabilities.py
     session.py (引导状态机)         models / kinds / actions      FILE_BACKEND / CLIPBOARD_BACKEND
     workflow.py (7 阶段管线)        validator / plc_addresses     check_capabilities()
     sources/ (Ardot/Figma/HTML)    point_table / script_lint            │
                   │                          │                  backend/facade.py
                   └──────────────────────────┴───────────────┬──────────┴──────────┐
                                                              ▼                     ▼
                                                       backend/file/        backend/clipboard/
                                                    codec + bridge_cache     compiler/ (8 模块)
                                                    export/ · rebuild_parts/ whitebox_props/charts
                                                    project/ · patch         profiles/V1R7C03SPC2
                                                    18 驱动/工程子系统表        qt/ (QDataStream)
                                                              │                     │
                                                              └──────────┬──────────┘
                                                                         ▼
                                                                     runtime/
                                                     controller(_lock) · tree_parts · window
                                                     launcher · simulator（隐形编译 + 截屏点击）
```

### 各层所有权与硬不变量

| 层 | 拥有 | 禁止反向依赖（由 `test_architecture_boundaries.py` 与 `test_transport_boundaries.py` 锁定） |
| --- | --- | --- |
| `src/itpeasy/dsl/` | `ScreenSpec`/`ProjectSpec`/`WidgetSpec`/`GroupSpec`、`ScreenKind`、30 类动作 codec、18 驱动 PLC 地址校验（`plc_addresses.py`）、点表导入（`point_table.py`）、QtScript 静态守卫（`script_lint.py`）、校验与主题 | 不依赖 `backend`、`runtime`、`bridge`、`mcp_server` |
| `src/itpeasy/profiles/` | 版本适配器基类、`V1R7C03SPC2` 清单、59 类控件目录、原生模板与 13 类上下文崩溃安全矩阵 | 绝不反向依赖 `backend` 或 `runtime` |
| `src/itpeasy/qt/` | 大端序 `QDataStream`、Qt4 `QVariant` 与元类型编解码 | 纯底层编解码，不依赖业务/后端 |
| `src/itpeasy/backend/` | 能力矩阵（`capabilities.py`）、协议契约（`protocols.py`）、统一门面（`facade.py`）、五类画面协议表（`screen_kinds.py`） | — |
| `src/itpeasy/backend/file/` | 加密 `.hmiproj` 读写（`codec.py` + `bridge_cache.py` 4 层缓存与 Tier 0 常驻 Worker）、`export/`、`rebuild_parts/`（14 阶段模块，含多页 `ScreenScene` `i18n` 与 `#AlarmBarFrame` QSS 同步）、`project/`、`patch.py`、工程数据表（`connections`/`tags`/`alarms`/`scripts`/`history`/`trends`/`recipes`/`mqtt`/`i18n`/`assets`/`eng_export`）；历史 `itpeasy.hmiproj` 仅保留兼容 shim | 不依赖 `bridge` 或剪贴板 Win32 |
| `src/itpeasy/backend/clipboard/` | Qt 4.8.6 剪贴板编译器（`compiler/` 8 模块）、`whitebox.py`、`whitebox_charts.py`；历史 `itpeasy.dsl.compiler` 仅保留兼容 shim | 不依赖 SQLite 行或项目树 OCR |
| `src/itpeasy/importers/` | 7 阶段确定性导入流水线（`workflow.py`/`stages.py`/`mapper.py`/`sources/`）与客户端无关状态机 `session.py`（`ImportSessionManager` + `ArdotSessionAdapter`） | 通过 `ApplyController` 协议解耦桌面执行 |
| `src/itpeasy/runtime/` | `BridgeController` 统一串行锁（`_lock`）、Win32 窗口/焦点/UIPI、项目树 OCR（`tree_parts/`）、非提权启动（`launcher.py`）、隐形桌面 `F5` 自动编译与 `HMISimulator` 截屏/点击验收（`simulator.py`） | 不持有 HTTP/MCP 协议逻辑 |
| `src/itpeasy/app/` | 跨传输层复用的应用编排（`doctor`/`routing`/`schema`/`validation`/`file_ops`/`import_session`/`resources`） | 消除 CLI / REST / MCP 胶水重复 |
| `src/itpeasy/mcp_server/`、`bridge/`、`cli.py` | 传输协议适配（27 MCP Tools + 4 Resources）、按需代理至 Desktop Bridge、毛玻璃 HUD、3 命令极简 CLI | `bridge/server.py` 严禁绕过 `BridgeController._lock` 或直接调 `ctypes` |

## 3. 关键子系统数据流

### 3.1 离线 `.hmiproj` 工程读写与 4 层 SQLite 桥（`backend/file/`）
- **加密格式**：24 字节明文头 + 厂商加密 SQLite 数据库，调用本机已安装 InoTouchPad 自带的 32 位 `sqlite3.dll`（SQLite 3.36.0）读写安全副本，绝不覆盖源工程或受保护安装目录。
- **4 层性能加速与自动降级（`bridge_cache.py`）**：
  1. **Tier 0 常驻 32 位 `--worker` JSONL stdio 进程**：热路径零 `CreateProcess`、零 CLR 冷启动、零临时文件，带空闲回收、精确超时强杀与崩溃自愈（全量测试耗时从 40 分钟压缩至 ~85 秒）。
  2. **Tier 1 内容寻址缓存 32 位 `.exe`**（`.NET Framework csc.exe /platform:x86` 一次编译原子落盘）。
  3. **Tier 2 32 位 PowerShell + 缓存 `.dll`**。
  4. **Tier 3 内存 `Add-Type` 兜底**。
- **多页重建与运行态一致**：`rebuild_parts/widget_pass.py` 在 `--no-source` 重建阶段为所有画面控件同步写入 `i18n`（`ClassName='ScreenScene'`），确保后台静默 `F5` 编译时非起始页的 `zh_CN.qm` 词条完整，不会在 `HMISimulator` 中出现文字空白。

### 3.2 隐形桌面编译与模拟器验收闭环（`runtime/simulator.py`）
1. 在临时隔离 Win32 `HiddenDesktop` 上以 `__COMPAT_LAYER=RunAsInvoker` 非提权启动 `InoTouchPad.exe`，自动确认旧版工程升级弹窗并发送 `VK_F5` 触发官方编译（全程不抢用户前台焦点与鼠标）。
2. 产出完整 `obj/*.sr` + `runtime.ini/db/bin` 后，自动执行 `audit_compiled_user_scripts` 扫描 `obj/images/UserScripts.js` 拦截 `SmartTags(...)` 与左值陷阱。
3. 在隐形桌面拉起 `HMISimulator.exe`，通过纯标准库 `detect_viewport_offset_rgb` 自动定位非对称外壳（如 IT7000）的精确画布原点，通过 `post_click`（含 `WM_ACTIVATE(WA_ACTIVE)` 激活前置）执行交互点击回归并输出 PNG 截屏。

### 3.3 外部设计稿强制导入状态机（`importers/session.py`）
为解决弱模型调用外部设计 MCP（如 Ardot）时易漏步、截断 JSONL 或绕过管线手写坐标的问题，采用客户端无关的持久化步进状态机：
1. `start`：解析设计 URL `?node_id=...`，持久化会话并输出唯一精确的 `next_required_call` JSON 模板。
2. `submit`：内置 HTTP(S) JSONL/JSON 自动下载，自动追踪并展开 `"children": "..."` / `omitted` 截断子树，自动将 Ardot `PAGE` 根节点拆分为逐容器 `capture_layout` 队列（`pending_layout_ids`），补采 13 项视觉属性，并在存在 `styleId` 时条件触发 `fetch_styles`。
3. `compile`：执行完整性与几何保真度双硬门禁，通过 7 阶段确定性导入流水线生成 Canonical `ProjectSpec`/`ScreenSpec` 并直接落盘重建 `.hmiproj` 与隐形编译验收。

## 4. 双后端能力矩阵

权威定义位于 [`src/itpeasy/backend/capabilities.py`](../src/itpeasy/backend/capabilities.py)：

| 能力 | 文件后端（`FILE_BACKEND`） | 剪贴板后端（`CLIPBOARD_BACKEND`） | 说明 |
| --- | :---: | :---: | --- |
| 离线执行 | ✅ | ❌ | 剪贴板后端需要运行中的 ITP 窗口与 UIAccess 桥 |
| 五类画面（`normal`/`template`/`popup`/`screen_in_screen`/`keyboard`） | ✅ | ✅ | 协议表统一收敛于 `backend/screen_kinds.py` |
| 空 `screen_in_screen` / `keyboard` | ✅ | ✅ | `normal` 画面仍禁止空画面 |
| `Group` 组合行 | ✅ 完整 | ⚠️ 仅新画面整屏 | 剪贴板不支持向已有画面追加 Group |
| 已有画面原地修改 | ✅ `patch`/`rebuild` | ❌ | 剪贴板仅支持追加或新建整屏 |
| 精确分配/保留 `ScreenList.Id` | ✅ | ❌ | 剪贴板只能在粘贴前预测 ID |
| 工程数据与工业子系统（PLC/变量/报警/脚本/日志/趋势/配方/MQTT/`i18n`/图片） | ✅ 完整支持 | ❌ | 剪贴板只承载画面与控件级负载 |
| `%2` / `%6` 引用重映射 | ✅ | ⚠️ 保守路径 | `%1`/`%3`/`%7`/`%10` 两端均原样保留 |
| 已知共同缺口 | ❌ | ❌ | `EmbedScreenView.screenId`、`KeyboardScreenId` 重映射暂未实现；`PrintBitMap` 保持 native |

## 5. 演进记录摘要（P30–v0.7.0）

- **P30–P31（架构边界奠基）**：落地 `dsl/kinds.py`、`backend/capabilities.py`、30 类动作 codec 注册表、`backend/file/` 与 `backend/clipboard/` 物理拆分、`backend/facade.py`、`rebuild_parts/` / `compiler/` / `export/` / `project/` / `tree_parts/` 模块化（核心子模块均 < 800 行，由拆分守护单测锁定）及 pytest 分组标记。
- **v0.3–v0.7（产品化与工业全栈闭环）**：引入 `app/` 统一应用服务层、27 MCP Tools + 4 Resources、Windows UIAccess 零 UAC 桌面桥与毛玻璃 HUD、18 驱动 PLC 地址强校验与点表导入、全部工业子系统读写、32 位 SQLite 4 层缓存与常驻 Worker、隐形桌面 `F5` 自动编译与模拟器验收、以及客户端无关设计稿导入状态机 `itp_import_session`。
