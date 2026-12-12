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
| `src/itpeasy/runtime/` | 串行桌面控制器（`_lock`）、Win32 窗口/焦点/UIPI/项目树 OCR、`simulator.py`（隐形桌面 `InoTouchPad.exe` `F5` 自动编译、同一工程文件占用预检、`UserScripts.js` 审计、`HMISimulator.exe` 截屏与点击交互验收） |
| `src/itpeasy/mcp_server/`、`bridge/`、`cli.py` | 客户端无关 Stdio MCP 服务端（29 Tools + 4 Resources，每次工具调用输出 `duration_ms` 结构化日志）、本地回环 HTTP/MCP 桌面桥与毛玻璃 HUD、极简 CLI（`mcp` / `bridge` / `doctor`） |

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
| **未发布（性能第一批）** | verify 编译前资源预检 `PROJECT_RESOURCES_MISSING`（不启 ITP）、partial-output 20s 静止早期中止、export 批量预载 `Screen.Id→Name`、patch `copy_project_dir` 默认 `true`（自动复制 `projectInfo.xml`/`logo.*`/资源目录） | 🚧 待发布 |
| **未发布（性能第二批）** | patch 单写工作副本省 1 次全库解密；append 审计 `query_many` 批量化；bridge Tier 主动探测 + 降级告警 + 修复 `cache_dir` 误禁用 Tier 0；`compile_project_hidden` **同一工程文件已打开**预检（拒绝并给 `itp_close_itp` 建议；不同工程文件不阻断）；MCP 每次工具调用输出 `duration_ms` 结构化日志 | 🚧 待发布 |
| **未发布（性能工作流与观测）** | SKILL/AGENTS 固化批量化性能工作流（一次 `patch`/`apply_screen`、一批一 `verify`、`rebuild` 优先、大工程 `out_spec_path` + `include_spec=false`）；MCP `tools/call` 结构化日志新增 `arg_summary`（`ops_count` 等白名单标量/计数，不记录完整 spec 与客户路径，JSON-RPC 结果结构不变） | 🚧 待发布 |
| **未发布（性能第三批）** | 隐藏编译固定等待调优：F5 前 1.5→0.5s、`stable_seconds` 1.6→0.8、`poll_interval_s` 0.5→0.25；模拟器 `settle_seconds` 3.5→2.0、窗口轮询 0.4→0.2，MCP/app 默认值同步；`partial_output_stale_seconds=20` 不变。ITP 门禁收窄为**同一工程文件**（精确路径/`samefile`，不同工程可并行）。模拟器现场副本实测 4.50s→3.0–3.3s，截图逐像素一致且非空；现场副本实际编译成功一次 8.589s/121 `.sr`。**编译前后对比、官方示例与裸目录回归因两个高完整性可见 ITP（PID 48264/16968）占用而阻塞，待协调独占后补测** | 🚧 待发布（部分实测） |
| **未发布（变量查询修复）** | `itp_hmiproj_info` 新增变量清单（`tags_count` + 分页 `names/items`，含 `group_id`/`group_name`）；短名/全名大小写不敏感互查（`Application.HMI.<短名>` 后缀匹配）；读取 `TagList` 组映射；`write_tags` 保留原 `GroupId`、支持 `TagSpec.group` 与默认组记录；`patch`/`append`/报警/导出的变量名解析同步支持短名 | 🚧 待发布 |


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

- **全量回归**：1,459 项测试（1 项平台跳过），依托 v0.6 常驻 32 位 Worker 桥，Windows 实机全量耗时约 **~100 秒**（公开仓离线子集约 15–30 秒）。
- **现场归因观测**：MCP 每次 `tools/call` 向 stderr 输出一行 `{"event":"mcp_tool_call","tool":...,"arg_summary":...,"duration_ms":...,"ok":...}`；`arg_summary` 只含白名单标量与计数（如 `ops_count`、`auto_compile`、`run_simulator`、`copy_project_dir`、`screen_id`），便于区分批量调用与逐控件调用，不记录完整 spec/工程内容，且不改变 JSON-RPC 结果结构。Skill / AGENTS 已写死对应的性能工作流硬规则。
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
- **编译产物完整性只做结构式资源判定**：`inspect_compile_artifacts` 现在会最小只读解析 `runtime.bin` 的 qres 名字表，要求 `obj/images/` 下每个非空 `.qm`/`.css` 都出现在名字表中；缺失时返回 `stage=resource-pack-incomplete` 并阻断模拟器。该判定覆盖「`runtime.db` 被外部进程占用 → ITP 静默跳过资源打包 → 非起始页文字全空」的故障形态，但**不替代**真正的渲染验收，也不遍历块流/校验 `.sr` 内容。
- **`runtime.db` 占用前置门禁**：`compile_project_hidden`、`run_simulator_verification` 与 `verify_hmiproj_simulator` 在清理/编译/启动模拟器前会探测工程根与 `obj/` 下的 `runtime.db`，被占用时返回 `error_code=RUNTIME_DB_LOCKED` 并给出占用路径与「关闭占用进程后重试」建议；不会静默继续。
- **现场副本实测（2026-12-11）**：在故障工程整目录副本上，`inspect_compile_artifacts` 返回 `complete=True`、`stage=runtime-bundle`（`runtime.bin` 名字表与容器内 `runtime.qrc` 的 141 条 + `images` 目录交叉一致）；无占用时 `check_runtime_db_locks` 返回 `False`，用 `CreateFileW` 独占持有 `runtime.db` 时返回 `True`/`RUNTIME_DB_LOCKED`；锁定时 `compile_project_hidden` 约 4 ms 内 `blocked`，`runtime.bin` 的哈希/mtime 与 121 个 `.sr` 均未变化。**该证据只证明门禁行为，不代表 ITP/HMISimulator 渲染验收通过。**
- **编译输入资源与快速失败**：`verify(auto_compile=true)` 启动 ITP 前识别只有 `.hmiproj` 的裸 patch 输出，约 1 ms 返回 `PROJECT_RESOURCES_MISSING`（同时报告缺失的 `fonts`/`images`/`plugins`/`logo.*`）；含工程载荷的目录（官方示例可能缺 `fonts`/`plugins`/`images`）不会被误杀。`patch` 默认已复制这些资源。隐藏编译在 `partial-output` 阶段 20s 无产物变化会提前失败，但 `no-output`（例如同一工程文件被占用/对话框卡住）仍要等满 `compile_timeout_s`。
- **固定等待缩短后的适用条件（性能第三批）**：隐藏编译 F5 前等待 0.5s、`stable_seconds=0.8`、轮询 0.25s；模拟器 settle 2.0s、窗口轮询 0.2s。判稳逻辑仍是「产物快照每次变化都重置计时」，因此持续写 `.sr` 的慢机不会被提前判失败；但若厂商在产物之间出现 >0.8s 的静默停顿（杀软扫描、超慢磁盘、超大工程），可能出现提前判定。模拟器已用现场工程只读副本实测：新 settle=2.0 两轮 3.276/2.981s，旧 settle=3.5 两轮 4.500/4.509s，四张首屏 PNG 逐像素一致且非空（1224×981、非零像素 83.67%）。隐藏编译在目标工程与已打开工程不同时成功一次（8.589s、121 `.sr`、产物完整、脚本审计通过）。
- **隐藏非提权 ITP 与可见高完整性 ITP 并存的已知边界（2026-12-11）**：机器上同时存在两个可见高完整性 ITP 时——PID 48264（客户参考工程，03:54 打开）与 PID 16968（owner 正在编辑的正式现场工程 `华创分切机屏幕V0R2.hmiproj`，11:17 打开）——本 worker（中等完整性）启动的隐藏非提权 ITP 可能**连续 45s 停在主页、编辑器窗口不就绪、F5 尚未发送**；进程/窗口跟踪与 ITP 日志确认该阻塞发生在窗口就绪前，**与 F5 前等待、`stable_seconds`、`poll_interval_s` 等本批等待常量调优无关**。本次决定**不关闭任何可见 ITP**；官方示例/裸目录编译前后对比待 owner 关闭可见 ITP 后补测。`partial_output_stale_seconds=20`、`compile_timeout_s=90` 未改。
- **变量查询现场核对（2026-12-12）**：在指定备份工程 `HMI_备份_20261210_1922` 的整目录临时副本上，`itp_hmiproj_info` 返回 `tags_count=10594`，`TagList` 组映射为 `1/2/3/301/10001`（`301=标签变量组_301`，5,590 个变量）；截图中的 30 个短名仅命中 7 个，其余 23 个在该 `.hmiproj` 的 `Tags` 表中确实不存在（全库后缀搜索 0 命中）。同一时刻正式目录 `HMI/华创分切机屏幕V0R2.hmiproj` 的只读副本命中 **29/30**（仅 `fUnwindDiameter` 不在 `Tags` 中），29 个均解析为 `Application.HMI.<短名>`、`group_id=301`、`group_name=标签变量组_301`。因此“查不到”的软件缺陷已修复（短名 0→29/30 可查）；备份工程内 23 个变量缺失属于数据来源/导入落盘问题，不是查询逻辑，需 owner 确认应使用哪份工程作为验收基线。
