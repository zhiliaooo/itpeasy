# 仓库指南

## 项目概述

`itpeasy` 是一个面向 **汇川 InoTouchPad（ITP）** 的 AI 原生工业 HMI 工具链（Python 3.11+，核心零第三方依赖）。对外唯一产品形态是 **MCP Server + Agent Skill**，底层采用**一份 Canonical DSL + 双执行后端**架构：
- **离线 `.hmiproj` 文件后端（`src/itpeasy/backend/file/`）**：通过本机 32 位厂商 `sqlite3.dll` 读写加密工程副本，支持 5 类画面全集、Group、精确 ID 与逐字节保真重建。
- **在线剪贴板与桌面桥后端（`src/itpeasy/backend/clipboard/` + `src/itpeasy/runtime/` + `src/itpeasy/bridge/`）**：编译大端序 Qt 4.8.6 剪贴板负载，并在 Windows ITP 设计器中执行带安全防护的聚焦、粘贴、截图与撤销闭环。

经过验证的兼容基线是 `V1R7C03SPC2`。除非版本配置路由明确允许，否则其他 ITP 版本均视为不受支持；`force_profile` 只是兼容性覆盖手段，不应作为常规设置。

## 架构与数据流

- **DSL 层（`src/itpeasy/dsl/`）**：版本无关的 `ScreenSpec`/`ProjectSpec` 数据类（`slots=True`）、`kinds.py`（5 类画面协议表）、`actions.py`（30 类语义动作 codec 注册表）、`validator.py`、`themes.py`。
- **应用服务层（`src/itpeasy/app/`）**：`validation.py`、`schema.py`、`doctor.py`、`routing.py`、`file_ops.py`、`import_session.py`、`resources.py`。统一编排用例并执行 `check_capabilities()` 门禁，消除 MCP / REST / CLI 重复胶水。
- **能力与协议边界（`src/itpeasy/backend/`）**：`capabilities.py` 声明并校验 `FILE_BACKEND` 与 `CLIPBOARD_BACKEND` 的差异；`facade.py` 暴露稳定后端入口；`protocols.py` 声明结构契约。
- **双执行后端**：
  - `src/itpeasy/backend/file/`：`.hmiproj` 加密 SQLite 桥（含 `bridge_cache.py` 4 层缓存 + Tier 0 常驻 Worker）、导出、局部补丁、重建（含多页 `ScreenScene` `i18n` 与 `#AlarmBarFrame` QSS 同步）、全栈工业子系统与工程行模型（历史 `itpeasy.hmiproj` 仅为兼容 shim）。
  - `src/itpeasy/backend/clipboard/`：Qt payload 编译器与白盒属性/图表编解码（历史 `itpeasy.dsl.compiler` 仅为兼容 shim）。
- **桌面运行期（`src/itpeasy/runtime/`）**：`BridgeController` 统一串行锁（`_lock`）、窗口/焦点/UIPI 检查、剪贴板写入、项目树 OCR、粘贴、截图、撤销，以及 `simulator.py`（隐形桌面 `F5` 编译、`UserScripts.js` 审计与 `HMISimulator` 截屏/点击验收；历史 `itpeasy.bridge.automation` 仅为兼容 shim）。
- **传输层**：
  - `src/itpeasy/mcp_server/server.py`：主产品入口（Stdio JSON-RPC 2.0 MCP，31 个 Tools + 4 个 Resources + 按需代理至 Desktop Bridge）。
  - `src/itpeasy/bridge/server.py`：本地回环 HTTP / Streamable `/mcp` 守护 + 透明毛玻璃 HUD；`/api/click` 与 `/api/keys` 默认 `403` 关闭（需 `--enable-debug-input`）。
  - `src/itpeasy/cli.py`：极简进程入口，仅暴露 `mcp`、`bridge`（`run|install|uninstall|status|start|stop`）与 `doctor`。
- **路径与配置（`src/itpeasy/paths.py`、`src/itpeasy/config.py`）**：运行期截图、日志、桥接缓存、导入会话与本地配置默认落盘到 `%LOCALAPPDATA%\itpeasy\`（支持 `ITP_DATA_DIR` / `ITP_CONFIG_PATH`）。`.hmiproj` 基线编解码密钥内置于 `codec.py`（不对外部用户暴露独立环境变量或配置项），合规与厂商协议风险已在 `README.md` 明示。
- **导入路径（`src/itpeasy/importers/`）**：客户端无关步进状态机 `session.py`（`itp_import_session`）+ 7 阶段确定性流水线（源识别 → IR → 画布门禁 → 规范化 → DSL 映射 → 校验 → 可选应用），默认在校验后停止。

## 关键目录

| 路径 | 用途 |
| --- | --- |
| `src/itpeasy/dsl/` | 标准画面/项目模型、5 类画面协议表、动作 codec、校验与主题。 |
| `src/itpeasy/app/` | 共享应用服务（校验、控件 schema、环境体检、`.hmiproj` 高层用例、MCP 资源）。 |
| `src/itpeasy/backend/` | 能力矩阵、facade、离线文件后端 (`file/`) 与剪贴板编译器 (`clipboard/`)。 |
| `src/itpeasy/profiles/` | 版本适配器基类与 `V1R7C03SPC2` 清单、控件目录、原生模板与安全矩阵。 |
| `src/itpeasy/version/` | 注册表/进程/剪贴板探测（含 `DisplayIcon`/`UninstallString` 回退）与严格路由。 |
| `src/itpeasy/qt/` | 大端序 `QDataStream`、变体和 Qt 元类型处理。 |
| `src/itpeasy/runtime/` | 串行桌面控制器、Win32 窗口/输入/截图与项目树 OCR 操作。 |
| `src/itpeasy/bridge/` | 本地 HTTP/MCP 守护、HUD 与 UIAccess 安装/启动管理。 |
| `src/itpeasy/mcp_server/` | Stdio MCP JSON-RPC 2.0 服务端与桥接代理。 |
| `src/itpeasy/assets/` | 随 wheel 打包分发的 Skill 与 UIAccess 宿主安装模板。 |
| `skills/itp-hmi-designer/` | 仓库根 Skill 镜像（测试锁定与 `src/itpeasy/assets/skills/` 逐字节一致）。 |
| `tests/fixtures/` | 脱敏后的剪贴板金样和导入器输入。 |

本地捕获文件应放在已被忽略的 `dumps/` 中；`itpeasy_test1/` 和生成的备份属于本地产物，不是源码。

## 开发与测试命令

在仓库根目录运行（未安装时设 `$env:PYTHONPATH = "src"` 或用 `python itp.py`）：

```powershell
# 环境自检（JSON 输出）
python itp.py doctor --json

# 启动 Stdio MCP / 本地 Desktop Bridge
python itp.py mcp --auto-start-bridge
python itp.py bridge --host 127.0.0.1 --port 17890

# 全量测试（基线运行器，不要求安装 pytest）
$env:PYTHONPATH = "src"; python -m unittest discover -s tests

# 快速子集（安装 dev 依赖后）
pytest -q -m "not slow"
```

## 性能与 MCP 调用批量化（硬规则）

- **一个画面/一批控件只允许一次写调用**：必须合并为一次 `itp_hmiproj_patch(ops=[...])` 或一次 `itp_apply_screen`；严禁逐控件多次调用（实测 30 次 `patch` 57.5 s vs 一次 30 ops 1.59 s，约 36×）。`ops` 按视觉 Z 轴顺序排列；失败整批不生效，不要用逐条重试试探。
- **一批改完只 `verify` 一次**：禁止每改一处就 `itp_hmiproj_verify`；只有需要视觉验收时才 `run_simulator=true`，仅检查产物时 `run_simulator=false`。
- **整页/整工程重建优先 `itp_hmiproj_rebuild`**：不要用 N 次 `patch` 拼整页；rebuild 会清除/重建未列出的画面并改变 id，`allow_partial=true` 不得随手打开。
- **大工程导出写文件而非内联**：`itp_hmiproj_export` 传 `out_spec_path` + `include_spec=false`；迭代期按 `screen_id` 导出并 `include_engineering_data=false`。`copy_project_dir` 默认已是 true，不要传 false（裸输出会让 `verify(auto_compile=true)` 等满 90 s 超时）。
- **调用前先读现状**：先用 `itp_hmiproj_info` / `itp_hmiproj_export(screen_id=...)` 读取目标画面，一次性生成完整 `ops` 后再发起唯一一次写调用。
- **MCP 观测日志只记录安全摘要**：`tools/call` 结构化日志的 `arg_summary` 只允许白名单标量与计数（如 `ops_count`），严禁写入完整 `spec`/工程内容、客户路径或图片数据；不得改变 JSON-RPC 结果结构。

## 代码规范与核心不变量

- 遵循 `from __future__ import annotations`、`@dataclass(slots=True)`、`pathlib.Path`、UTF-8 JSON (`ensure_ascii=False`)。
- 所有桌面与剪贴板变更必须置于 `BridgeController._lock` 内，禁止在 `bridge/server.py` 中绕过锁或直接调用 `ctypes`。
- 严禁在源码中硬编码个人本机路径（`D:/...`）。
- **现场工程备份必须整目录**：修改客户 `.hmiproj` 前备份整个 HMI 项目文件夹（`.hmiproj` + `images/` + `fonts/` + `plugins/` + `projectInfo.xml`），禁止只备份单个 `.hmiproj`。
- **ITP 单实例按工程文件，不是全局单实例**：同一个 `.hmiproj` 不能同时被两个 InoTouchPad 实例打开，但不同工程文件可以并行打开。隐藏编译（`compile_project_hidden`）只在**目标工程文件本身**已在 ITP 窗口中打开时返回 `blocked` 并给出 `itp_close_itp` 建议；不得恢复“检测到任意 `InoTouchPad.exe` 就阻断”的全局门禁。
- 保持 `tests/test_architecture_boundaries.py` 与 `tests/test_transport_boundaries.py` 锁定的单向依赖（`profiles` 绝不反向依赖 `backend`）。
- 编解码器必须保留未知/原始头部、QVariant、XML 和尾部字段；二进制往返必须逐字节一致。
- 只写入四种核心 `InoTouchPad/...` 剪贴板格式，绝不手动构造 OLE `DataObject` / `Ole Private Data`。
- DSL 控件顺序就是视觉 Z 轴顺序：背景/卡片必须放在其内容之前。
- 修改桌面功能后需做视觉验收；编译/字节往返通过不等价于 ITP 渲染通过。
