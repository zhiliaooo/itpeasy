# itpeasy 现状（v0.7.6，2026-12-10）

> 一页式项目现状说明。架构边界见 [`ARCHITECTURE.md`](ARCHITECTURE.md)，版本与控件兼容矩阵见 [`COMPATIBILITY.md`](COMPATIBILITY.md)，版本变更见 [`../CHANGELOG.md`](../CHANGELOG.md)，测试分组见 [`../tests/README.md`](../tests/README.md)。

## 1. 架构边界：一份 DSL，两个执行后端，统一应用层

**DSL 只有一份（Canonical HMI DSL v1.0）；执行后端有两个：离线 `.hmiproj` 文件后端与在线 Qt 剪贴板/桌面桥后端；对外唯一产品形态为客户端无关的 MCP Server（29 Tools + 4 Resources）+ Agent Skill。**

```text
                     自然语言 / 外部设计稿（Ardot / 位图截图 / Figma / Stitch / HTML）
                                       │
                    importers/session.py (itp_import_session 状态机)
                    importers/workflow.py (7 阶段确定性导入管线)
                                       │
                           Canonical JSON DSL v1.0
                                       │
                      src/itpeasy/dsl/（模型、校验、动作 codec、18 驱动地址、脚本 lint、点表）
                                       │
                      src/itpeasy/app/（共享应用服务 + check_capabilities() 门禁）
                                  ╱         ╲
             backend/file/                     backend/clipboard/
             加密 SQLite（Tier 0~3 桥）         Qt 4.8.6 payload 编译器
             5 类画面 + 工程数据表 + i18n        profiles/V1R7C03SPC2 + qt
                                  ╲         ╱
                 runtime/（隐形编译/模拟器验收 + 串行桌面控制）
                                       │
                 mcp_server/（29 Tools + 4 Resources） / bridge/ / cli.py
```

| 层 | 核心职责 |
| --- | --- |
| `src/itpeasy/dsl/` | `ScreenSpec`/`ProjectSpec`、5 类画面协议表、30 类语义动作 codec、18 驱动 PLC 地址强校验（`plc_addresses.py`）、CSV/TSV/JSON 点表导入（`point_table.py`）、QtScript 9 大原厂陷阱静态守卫（`script_lint.py`）、校验与主题 |
| `src/itpeasy/app/` | 共享应用服务：`doctor`、`routing`、`schema`、`validation`、`file_ops`、`import_session`、`resources` |
| `src/itpeasy/backend/capabilities.py` | `FILE_BACKEND`、`CLIPBOARD_BACKEND`、`check_capabilities()` 结构化能力诊断 |
| `src/itpeasy/backend/file/` | 加密 `.hmiproj` 读写、Tier 0 常驻 Worker + 32 位 EXE 缓存桥（`bridge_cache.py`）、导出（含工程数据反读）、局部无损补丁（`patch.py`）、重建（含多页 `ScreenScene` `i18n` 与 `#AlarmBarFrame` QSS 同步）、全套工业子系统（连接/变量/报警类/报警/脚本/调度/日志/趋势/配方/MQTT/32 语种 `i18n`/图片资产） |
| `src/itpeasy/backend/clipboard/` | 大端序 Qt 4.8.6 剪贴板编译器、`whitebox_props.py`、`whitebox_charts.py` |
| `src/itpeasy/importers/` | 7 阶段确定性导入流水线 + 客户端无关引导状态机 `session.py`（`ArdotSessionAdapter` + `ImageSessionAdapter` 位图量尺/裁片/像素 Diff 门禁） |
| `src/itpeasy/runtime/` | 串行桌面控制器（`_lock`）、Win32 窗口/焦点/UIPI/项目树 OCR、`simulator.py`（隐形桌面 `InoTouchPad.exe` `F5` 自动编译、`UserScripts.js` 审计、`HMISimulator.exe` 截屏与点击交互验收） |
| `src/itpeasy/mcp_server/`、`bridge/`、`cli.py` | 客户端无关 Stdio MCP 服务端（29 Tools + 4 Resources）、本地回环 HTTP/MCP 桌面桥与毛玻璃 HUD、极简 CLI（`mcp` / `bridge` / `doctor`） |

## 2. 版本里程碑

| 版本 / 阶段 | 核心交付 | 状态 |
| --- | --- | :---: |
| P30–P31（v0.2） | 一份 DSL + 双后端能力矩阵、30 类动作 codec、`backend/file` 与 `backend/clipboard` 模块拆分、架构与传输边界守护 | ✅ 已完成 |
| v0.3.0 | Windows UIAccess 零 UAC 桌面桥与毛玻璃 HUD、Stdio MCP Server、自动选轨与降级 | ✅ 已完成 |
| v0.4.0–v0.4.1 | QtScript 静态守卫、脚本/调度/数据日志/报警日志/趋势/配方/MQTT 子系统、32 语种 `i18n`、工程数据无损反读、隐形桌面 `F5` 自动编译 → `HMISimulator` 截屏全闭环 | ✅ 已完成 |
| v0.5.0 | 18 原厂验证 PLC 驱动与地址强校验、CSV/TSV/JSON 点表一键导入、动态显隐 `visibility`、自定义图片资产 `images[]`、`UserScripts.js` 编译审计、白盒高级图表（饼图/XY/动态曲线/监控表/列宽） | ✅ 已完成 |
| v0.6.0 | 32 位 SQLite 桥 4 层缓存 + 常驻 JSONL Worker（全量回归 35x 提速至 ~85s）、`AlarmClassSpec` 4 态配色/3 态文案、动态限值 `limit_tag` 与 PLC 确认位、`NumberIOField`/`AlarmBar`/`Timer`/`TrendView` 高频属性修复 | ✅ 已完成 |
| v0.7.0 | 客户端无关设计稿强制导入状态机 **`itp_import_session`**（Ardot JSONL 自动下载、截断展开、`PAGE` 多容器布局队列、双硬门禁、一键直出 `.hmiproj`）、多页离线重建 `ScreenScene` `i18n` 自动同步、隐形 `HMISimulator` `WM_ACTIVATE` 点击修复、`screen_key` 导航目标注册 | ✅ 已完成 |
| **v0.7.2** | 通用「图片 → HMI」步进状态机 **`itp_import_session(source="image")`**（非标分辨率确认门禁、分栏/侧边栏量尺刻度图、黑边裁除与异比例防畸变、Logo/P&ID 无损裁片自动转原生 `GraphicsView`、无头 Edge 像素 Diff 硬门禁与三联热力图）、离线圆角/边框文本展开、HTML 混合文本/Flex 居中/按钮/数值域增强、`HMIRuntime` 任意分辨率精准选窗 | ✅ 已发布 |
| **v0.7.3** | 控件类型不确定时的**用户确认门禁**（`WIDGET_TYPE_CONFIRMATION_REQUIRED` 返回 + `questions[]` + `submit(artifact="decisions")` / `accept_defaults`）、小徽标内文字对称居中、匿名 `+/-` 步进/选项行/数值框语义分类 | ✅ 已发布 |
| **v0.7.4** | 原生控件 decision 白名单对齐 **59 类**与 native 直出（`symbolic_io_field`/`table`/`trend_view` 等）、透明无边框数值/字符/时间字段识别与确认门禁、公开仓增量发布 | ✅ 已发布 |
| **v0.7.5** | 已有工程增量追加 **`itp_hmiproj_append`**、EIPTagsAccess raw 驱动透传、patch 自动补 `tagId`/位写模式、导出名对齐 `Screen.Name`、多页 PAGE 选页门禁、rebuild 部分 spec 安全门禁、UIPI 结构化建议、ITP 占用防护与 **`itp_close_itp`** 一键保存关闭 | ✅ 已发布 |
| **v0.7.6** | 现场工程备份规则：修改 `.hmiproj` 前必须备份**整个 HMI 项目文件夹**（含 `images/`、`fonts/`、`plugins/`、`projectInfo.xml`），禁止只备份单个 `.hmiproj`；SKILL 双镜像与 AGENTS.md 同步 | ✅ 已发布 |

## 3. 双后端能力对比摘要

权威来源：[`src/itpeasy/backend/capabilities.py`](../src/itpeasy/backend/capabilities.py)（亦通过 MCP Resource `itpeasy://docs/backend-capabilities` 暴露）。

| 能力 | 离线 `.hmiproj` 文件后端 | 在线剪贴板 / 桌面桥后端 |
| --- | :---: | :---: |
| 离线执行（不抢桌面焦点） | ✅ | ❌ 需 ITP 桌面会话 |
| 五类画面（normal/template/popup/screen_in_screen/keyboard） | ✅ | ✅ |
| 局部无损修改 / 整工程重建 | ✅ `patch` + `rebuild` | ❌ 无通用原地 patch |
| Group 组合行 | ✅ 完整支持 | ⚠️ 仅新画面一次性整屏粘贴 |
| 精确分配/保留 `ScreenList.Id` | ✅ | ❌ 粘贴时由 ITP 分配 |
| 工程数据表（18 驱动/变量/报警/脚本/日志/趋势/配方/MQTT/`i18n`/图片） | ✅ 完整读写与反读 | ❌ 仅画面与控件 |
| `%2`（画面）/ `%6`（控件）引用重映射 | ✅ | ⚠️ 仅 raw native 保守路径 |
| `%1` / `%3` / `%7` / `%10` 重映射 | ❌ 原样保留 | ❌ 原样保留 |
| 自动化验收闭环 | DB 校验 + 隐形 `F5` 编译 + `HMISimulator` 截屏/点击 | 编辑器贴入 + 画布截图 + `Ctrl+Z` |

## 4. 自动化测试现状

基线运行器为 Python 标准库 `unittest`（零第三方依赖），`pytest` 作为可选 `dev` 依赖提供按模块分组运行能力：

- **全量回归**：1,281 项测试，依托 v0.6 常驻 32 位 Worker 桥，Windows 实机全量耗时约 **~75 秒**（公开仓离线子集约 15–30 秒）。
- **常用命令**（详细模块分组见 [`../tests/README.md`](../tests/README.md)）：
  ```powershell
  $env:PYTHONPATH = "src"; python -m unittest discover -s tests
  pytest -q -m "not slow"
  pytest -q -m file        # 或 dsl / clipboard / transport / slow
  ```

## 5. 诚实的已知边界

- **V1R8 仅 Level B 静态评估**：`V1R8C01SPC0Beta` 仅完成只读静态 diff（Qt 4.8.6、`sqlite3.dll`、加密头与核心表结构一致，+46 新增属性 / 0 删除），尚未做真机桌面与样本验收，严格路由下仍默认拦截。
- **`report_view` 编辑器不绘制**：即使注入完整 `ReportList`/`ReportCell`/`Tags`，ITP 编辑器画布也不直接绘制报表，需通过 `HMISimulator` 或真机验收。
- **少量深层引用重映射缺口**：`EmbedScreenView.screenId` 与 `KeyboardScreenId` 的跨工程 ID 重映射尚未实现；`%1`/`%3`/`%7`/`%10` 原始参数按原文保留；`PrintBitMap` 的 7 个未设置参数保持 native。
- **设计稿复杂自定义矢量**：位图截图路线（`itp_import_session(source="image")`）已支持通过 `submit(artifact="crops")` 将任意 Logo/图标/P&ID 工艺图无损裁片并自动转为原生 `GraphicsView` 入库 `images[]`；Ardot 矢量路线仍以标准控件与基础形状为主，极复杂自定义 SVG 路径会记入 `report.warnings` 跳过。
- **视觉验收铁律**：编译通过、DB `integrity_check=ok` 或字节往返一致不等价于真机渲染完美；重要多页画面仍建议走 `itp_hmiproj_verify(auto_compile=true)` 查看 `HMISimulator` 实机截屏。
