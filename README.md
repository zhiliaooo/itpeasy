# itpeasy

面向 **汇川 InoTouchPad (ITP)** 的 **AI 原生工业 HMI 设计与工程生成引擎**（MCP Server + Agent Skill + 离线 `.hmiproj` 文件后端 + 可选 Windows UIAccess 桌面桥），**核心零第三方依赖（纯 Python 3.11+ 标准库）**。

用户无需学习任何命令行参数——装好之后，全程在 **Cursor / Claude Code / Claude Desktop / Antigravity** 等 AI 客户端里用自然语言对话画屏、改工程、导设计稿并做视觉验收。

---

## 一句话让你的 AI 帮你装好

把下面这句话直接发给你的 AI 客户端（Cursor / Claude Code / Antigravity 等）：

> 请阅读本仓库的 `README.md`，按其中的「AI 客户端自动安装步骤」帮我在本机安装 `itpeasy`，配置好 MCP Server 和 `itp-hmi-designer` Skill，并运行 `itpeasy doctor --json` 告诉我当前环境状态。

---

## AI 客户端自动安装步骤（机器可执行清单）

> 面向 AI Agent 的精确安装指引；按顺序执行即可，无需猜测路径。

### 1. 安装 `itpeasy`（Python 3.11+，Windows 推荐）

```powershell
# 从本地克隆或 GitHub 仓库安装（推荐使用独立工具环境或虚拟环境）
pip install .
# 如需在实时桌面桥中使用多页工程树 OCR，可加装可选依赖：
# pip install ".[ocr]"
```

安装后全局（或当前虚拟环境 `Scripts/`）将提供唯一入口命令 `itpeasy`（仅包含 3 个进程/自检命令：`mcp`、`bridge`、`doctor`）。

### 2. 配置 MCP Server

将以下配置写入用户 AI 客户端的 MCP 配置文件（例如 Antigravity `~/.gemini/config/mcp_config.json`、Cursor `.cursor/mcp.json` 或 Claude Desktop `claude_desktop_config.json`）。若安装在虚拟环境中，请将 `command` 写为该虚拟环境中 `itpeasy.exe` 的绝对路径：

```json
{
  "mcpServers": {
    "itpeasy": {
      "command": "itpeasy",
      "args": ["mcp", "--auto-start-bridge"],
      "env": {
        "PYTHONUTF8": "1"
      }
    }
  }
}
```

### 3. 安装伴生 Skill（推荐）

将仓库内的 [skills/itp-hmi-designer](skills/itp-hmi-designer)（或已安装包内的 `itpeasy/assets/skills/itp-hmi-designer`）完整复制到目标 AI 客户端的 skills 目录：

- **Cursor / Claude Code / Antigravity**：复制到对应客户端的 `skills/itp-hmi-designer/` 目录。
- **纯 MCP 客户端（不支持 Skill）**：无需复制，`itpeasy` 已通过 MCP `resources`（`itpeasy://docs/dsl-schema`、`itpeasy://docs/design-system`、`itpeasy://docs/qss-cookbook`、`itpeasy://docs/backend-capabilities`）自动暴露完整 DSL 字段规范与设计指南。

### 4. 离线 `.hmiproj` 后端说明（开箱即用）

本机已安装汇川 InoTouchPad 时，`itpeasy` 会通过 Windows 注册表自动发现安装目录及 32 位 `sqlite3.dll`，**安装后无需额外配置即可直接离线读取/导出/重建 `.hmiproj` 工程副本**（未打开项目或新建项目默认走文件轨；若未找到本地 `sqlite3.dll` 则自动降级走剪贴板轨）。

如 InoTouchPad 安装在非常规路径且未写入注册表，可在 `%LOCALAPPDATA%\itpeasy\config.json` 中指定 `vendor_dir`（或设置环境变量 `ITP_VENDOR_DIR`）：

```json
{
  "vendor_dir": "D:\\Application\\InoTouchPad"
}
```

> ⚠️ **合规与厂商协议风险提示**：离线 `.hmiproj` 直读写路线会调用本机已安装 InoTouchPad 自带的 `sqlite3.dll` 直接读写工程副本，详见文末「合规与风险声明」。如你的使用环境禁止直接读写加密工程文件，可随时切换纯剪贴板路线。

### 5. 安装 Windows UIAccess 桌面桥（可选，仅在线自动贴屏与截图验收需要）

因为 `InoTouchPad.exe` 默认以管理员权限运行（UAC `0x3000`），如果希望 AI **实时将画面自动 `Ctrl+V` 贴入正在打开的 ITP 编辑器并自动截图验收**，只需一次性执行：

```powershell
itpeasy bridge install
```

- 仅安装时触发一次 UAC，将极简自签名宿主装入 `C:\Program Files\itpeasy\itpeasy-bridge-uiaccess.exe`（不开机自启，随时可 `itpeasy bridge uninstall` 完整清理）。
- 之后 MCP 在调用桌面工具时会自动零 UAC 按需拉起桌面桥，并在右上角显示透明毛玻璃悬浮状态窗（HUD）。

### 6. 验收自检

```powershell
itpeasy doctor --json
```

或重启 AI 客户端后直接调用 MCP 工具 `itp_doctor`，确认：
- `itp.profile.status` 为 `exact` 或 `family_fallback`（基线 `V1R7C03SPC2`，支持 59 类控件）；
- `file_backend.ready`（离线改工程路径）或 `desktop_bridge.uiaccess_installed`（在线自动贴屏路径）至少有一条就绪。

---

## 核心能力一览（全部通过 MCP 暴露）

### 离线与元数据工具（零权限、无需打开 ITP）
| MCP 工具 | 用途 |
| --- | --- |
| `itp_doctor` | 一键体检 Python、ITP 版本与目录、`.hmiproj` 就绪度、桌面桥与可选依赖 |
| `itp_plan_backend` | 按“已打开走剪贴板 / 未打开或新建走文件轨 / 文件轨不满足自动降级剪贴板”自动规划执行后端 |
| `itp_widget_schema` | 查询 59 类控件的真实 Qt 属性、类型、枚举、信号及上下文崩溃风险标记 |
| `itp_validate_screen` / `itp_validate_project` | 校验单页 / 多页 Canonical DSL 及目标后端能力矩阵（`backend: "file" \| "clipboard"`） |
| `itp_hmiproj_info` | 只读查看加密 `.hmiproj` 工程摘要与 5 类画面清单 |
| `itp_hmiproj_export` | 将已有 `.hmiproj` 工程导出为标准 DSL JSON + `.provenance.json` |
| `itp_hmiproj_rebuild` | 有源保真或无源编译重建 `.hmiproj` 副本（拒绝覆盖源工程，默认拦截 13 类崩溃控件） |
| `itp_import_design` | 7 阶段精准导入腾讯 Ardot、Figma、Google Stitch、HTML/Tailwind 设计稿 |

### 在线桌面联动工具（配合运行中的 InoTouchPad）
| MCP 工具 | 用途 |
| --- | --- |
| `itp_get_environment` | 探测当前 ITP 窗口、剪贴板版本与 UIPI 自动粘贴就绪度 |
| `itp_launch_itp` | 通过主桌面桥自动启动 InoTouchPad（可选直接打开指定 `.hmiproj`）并等待主窗口就绪 |
| `itp_apply_screen` / `itp_apply_project` | 编译 Qt 4.8.6 剪贴板并自动聚焦、粘贴、多页编排与截图视觉验收 |
| `itp_list_screens` / `itp_open_screen` | 读取/打开当前 ITP 工程树中的普通画面、弹窗与模板 |
| `itp_focus_window` / `itp_capture_canvas` / `itp_undo` | 聚焦窗口、截取画布 PNG、`Ctrl+Z` 撤销 |
| `itp_inspect_clipboard` / `itp_probe_clipboard_version` | 解析实时剪贴板并针对新版本 ITP 生成兼容性差异报告 |

### 内置 MCP Resources
- `itpeasy://docs/dsl-schema`：Canonical DSL v1.0 完整字段规范、黄金 JSON 样例与全部 59 类控件速查表
- `itpeasy://docs/design-system`：工业 HMI 网格、触控尺寸、配色与 Z-order 规范
- `itpeasy://docs/qss-cookbook`：实机验证的 Qt 4.8.6 QSS 样式速查表
- `itpeasy://docs/backend-capabilities`：文件后端 vs 剪贴板后端能力矩阵

---

## 支持的 ITP 版本与多版本安全策略

`itpeasy` 将 **Canonical HMI DSL** 与 **目标 InoTouchPad 软件版本协议** 解耦，采用 **Strict-by-Default（默认严格拦截）** 保护策略，避免将不兼容二进制写入工程导致 ITP 崩溃：

| ITP 版本 | 匹配级别 | 状态 | 运行行为 |
| --- | :---: | :---: | --- |
| **`V1R7C03SPC2`** | `exact` | ✅ 已验证基线 | Qt 4.8.6，59 类控件（15 手写 + 44 原生模板），文件轨与剪贴板轨双后端验证通过 |
| **`V1R7C03*`**（如 `SPC1`/`SPC3`/`SPC5`） | `family_fallback` | ⚠️ 同系兼容 | 发出告警后复用 `V1R7C03SPC2` 协议放行；建议先在 ITP 复制 1 个控件并让 AI 调 `itp_probe_clipboard_version` 复核 |
| **`V1R8C01SPC0Beta`** | `unsupported` | 🔬 Level B 静态评估 | `QtCore4.dll`/`sqlite3.dll`/加密头与基线一致（+46 属性、0 删除），缺真机样本暂未注册 profile，默认拦截 |
| **其他版本**（如 `V1R7C02*`、`V1R8+` 等） | `unsupported` | 🛑 默认拦截 | 拒绝写入剪贴板，防止破坏工程或引发崩溃 |

### 版本探测与多版本共存
- **自动探测优先级**：显式参数 → 环境变量 `ITP_TARGET_VERSION` → 实时剪贴板 XML（`<ClipBoard Version=...>`）→ Windows 注册表 → 运行中 ITP 进程。
- **本机同时装了多个 ITP 版本时**：可在 MCP `env` 中设置 `ITP_TARGET_VERSION`（例如 `"V1R7C03SPC2"`），或先在目标 ITP 窗口内复制任意 1 个控件，让工具自动锁定当前窗口版本。
- **遇到未验证版本怎么办**：
  1. 在你的 ITP 空白画面中复制 1 个基础控件（如文本或数值域），让 AI 调用 **`itp_probe_clipboard_version`** 生成结构与属性差异报告（Level A / B / C）；
  2. 如需在**备份副本**上自行尝试兼容，可在调用工具时显式传入 `force_profile: "V1R7C03SPC2"`（风险自担，切勿在原工程直接测试）。

完整控件能力矩阵与新版本适配流程见 [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md)。

---

## 合规与风险声明（`.hmiproj` 文件直读写路线）

> ⚠️ **使用前请务必阅读**

`itpeasy` 提供**离线 `.hmiproj` 文件直读写**与**在线剪贴板/桌面桥**两条技术路线，其中离线 `.hmiproj` 路线存在以下需要注意的厂商协议与合规边界：

1. **厂商授权协议风险**：离线 `.hmiproj` 后端通过调用用户本机已合法安装的汇川 InoTouchPad 自带 `sqlite3.dll` 直接读写 `.hmiproj` 加密工程副本。该互操作实现基于可观测的文件格式与本地运行时接口，**并非汇川官方支持或授权接口**，可能触及厂商最终用户许可协议（EULA）中关于逆向工程、解密或未经授权访问专有工程格式的限制条款。
2. **仅限合法互操作与自担风险**：本项目为独立第三方开源工具，与汇川技术（Inovance）无任何官方关联或背书。离线 `.hmiproj` 能力仅供学习研究、个人或已获合法授权环境下的 HMI 工程互操作使用；使用该路线产生的任何合规风险、工程损坏、版本不兼容或产线停机风险均由使用者自行承担。
3. **生产环境与强合规替代方案**：
   - 严禁直接覆盖原始工程文件（工具默认拒绝覆盖源文件与安装目录，但仍建议操作前做好版本备份，修改后务必在 InoTouchPad 中打开副本执行保存与编译以刷新 `runtime.bin`）。
   - 若你的公司/项目合规策略不允许直接读写 `.hmiproj` 加密文件，请**仅使用在线剪贴板/桌面桥路线**（`itp_apply_screen` / `itp_apply_project`），避免调用 `itp_hmiproj_*` 工具。

---

## 开发与架构文档

- 架构边界与双后端契约：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · [docs/STATUS.md](docs/STATUS.md)
- 运行自动化测试（开发贡献者）：
  ```powershell
  python -m unittest discover -s tests
  # 或安装 dev 依赖后跑快速子集：
  pytest -q -m "not slow"
  ```

## License

[MIT](LICENSE)
