# 更新日志（Changelog）

本文档记录 `itpeasy` 每个版本的重要变更。

## [0.7.6] - 2026-12-10

### 现场工程备份规则与文档同步
- **整目录备份强制规则**：修改现场 `.hmiproj` 前必须备份整个 HMI 项目文件夹（`.hmiproj` + `images/` + `fonts/` + `plugins/` + `projectInfo.xml`），禁止只备份单个 `.hmiproj`；原因是 `.hmiproj` 不自包含，编译/运行依赖同级资源。
- `skills/itp-hmi-designer/SKILL.md`（仓库根与 `src/itpeasy/assets/skills/` 双镜像逐字节一致）与 `AGENTS.md` 已同步该规则。
- 本版为规则/文档修正，无代码行为变更；全量回归保持 1,366 项全绿。

## [0.7.5] - 2026-12-10

### 真实现场工程增量编辑、EIPTagsAccess 透传与 ITP 保存关闭闭环
- **已有工程增量追加（`itp_hmiproj_append`）**：新增 `action="screen"|"widgets"`，在已有 `.hmiproj` 副本上追加普通画面或控件；旧 `ScreenList/Screen/Connections/Tags/i18n` 行逐字节不变（逐表 SHA-256 审计），自动写 i18n、图片、导航解析，并按项目已有 `Tags.Name` 绑定 `tagId`；失败不留半成品。
- **`bind_control_tag` 自动补齐**：控件缺少 `tagId` 时按编译器顺序插入；BitButton 绑位标签自动补 `writeTagMode=3`/`animated`，已有非 3 模式仍拒绝。
- **EIPTagsAccess / raw 驱动透传**：`ConnectionSpec.driver_mode="raw"`，校验/导出/点表全链路保留原始驱动与 `LREAL/REAL/BOOL` 符号地址；坏 BLOB 仍非致命记入 `unsupported_connections`。
- **导出与 patch 命名对齐**：导出控件名优先数据库 `Screen.Name`，重名按 Id 稳定去重；`patch` 可直接用导出名绑定。
- **rebuild 安全门禁**：部分 spec 会清空未列出画面时默认拒绝，`allow_partial=true` 显式放行。
- **多页 PAGE 导入选页门禁**：提交多页 `PAGE/DOCUMENT/CANVAS` 树时返回 `PAGE_SELECTION_REQUIRED` 与页面候选，compile 继续被完整性门禁拦住。
- **UIPI 结构化恢复建议**：权限不匹配时返回 `UIPI_PRIVILEGE_MISMATCH` 与「非提权重启 ITP / 安装 UIAccess 桥 / clipboard_only」三条建议。
- **写库前 ITP 占用防护**：文件锁检测（`ERROR_SHARING_VIOLATION`/`ERROR_LOCK_VIOLATION`）+ ITP 窗口标题匹配；输出被 ITP 打开时默认阻断 `ITP_PROJECT_OPEN`，源工程打开仅警告；新增 `itp_close_itp` 一键 `Ctrl+S` 保存并 `Alt+F4` 关闭，处理保存确认框并验证进程退出。MCP 工具总数 29。
- 全量回归 **1,366 项**全部通过（1 项平台 skip）。

## [0.7.4] - 2026-12-10

### 原生控件直出、透明字段识别与确认门禁扩展
- **decision 白名单对齐 59 类（`importers/mapper.py`）**：`DECISION_TYPES` 与 profile `load_widget_catalog()` 完全对齐（`catalog.json` + 全部 `native_templates.json`），`symbolic_io_field`、`table`、`trend_view`、`alarm_bar` 等原生控件可直接通过 `submit(artifact="decisions")` 指定；新增通用 native 发射分支，避免非基础类型落回 `text`。
- **透明无边框字段识别**：命名输入不再要求填充/边框；透明数值按空间证据（右对齐、单位、冒号标签/KPI 标题、步进邻接）自动识别为 `number_field`（只读 `Output` / 可编辑 `InOutput`），并保持 `bg_color="transparent"`、`border_width=0`、`border_radius=0`。
- **不确定字符值向用户提问**：弱证据透明数值、值位字符文本（左侧 `xxx：` 或右对齐行内单元格）、值位时间显示（如 `16:42`）不再静默落成 `text`，而是进入 `WIDGET_TYPE_CONFIRMATION_REQUIRED` 门禁，候选分别为 `number_field:output/number_field/text`、`string_field/symbolic_io_field/text`、`datetime/string_field/text`。
- **发布流程**：公开仓切换为增量提交与 fast-forward 推送（私有脚本 `tools/release/publish_public.py`）。
- 全量回归 **1,289 项**全部通过。

## [0.7.3] - 2026-12-08

### 控件类型不确定时向用户确认的门禁与语义分类修复
- **通用「控件类型确认」门禁（`importers/mapper.py`、`importers/session.py`、`app/import_session.py` 与 MCP `itp_import_session`）**：
  - 新增低置信度标记：当圆角短文本无命名/无交互、或数值框无命名/无步进邻接/非只读时，标记 `data-hmi-confidence="low"` 并给出候选与推荐。
  - `compile` 检测到未确认的控件类型时返回 `needs_user_input: true` / `WIDGET_TYPE_CONFIRMATION_REQUIRED` 与 `questions[]`（含 `text`、`bbox`、`candidates`、`recommended`、`ask`），阻断最终 `spec` 落盘。
  - 用户答复通过 `submit(artifact="decisions", data={"decisions": [...]})` 记录到 `state.type_decisions`，重新 `compile` 自动应用；用户同意推荐时可传 `accept_defaults=true` 一次放行。
- **小徽标内单文本对称居中（`mapper.py`）**：新增 `_find_enclosing_centered_badge`，在圆形/圆角方块/矩形内将唯一短文本自动改为 `align="center"`，抵消 `TextField` 左对齐自带的 4px 内边距，修复数字/短文本偏右。
- **工业 HMI 控件语义分类（`mapper.py`）**：`+`/`-` 步进按钮、数字选项按钮组、数值输入/只读显示框（`number_field` 与 `editMode` `InOutput`/`Output`）、静态状态胶囊防误判；HTML 纯数值 `<input>` 自动升级为 `number_field`。
- 全量回归扩充至 **1,286 项**（含新增 3 项控件类型确认门禁单测），全部通过。

## [0.7.2] - 2026-12-08

### 通用「图片 → HMI」步进导入状态机（`source="image"`）与离线/HTML/模拟器 6 项核心修复
- **客户端无关位图截图复现状态机（`importers/image_blueprint.py`、`importers/image_session.py`、`itp_import_session(source="image")`）**：
  - **目标 HMI 分辨率询问门禁（`CANVAS_SIZE_REQUIRED`）**：省略 `canvas` 且源图并非标准 ITP 分辨率时强制返回 `needs_user_input: true` 与候选尺寸，杜绝弱模型私自默认 `1024×768`。
  - **全风格通用量尺与分栏引擎（零强依赖，内置纯标准库 PNG 兜底）**：保守裁除截图外围纯色黑边/白边（`auto_trim_margins=true`）；源图与目标屏纵横比相差 >6% 时自动切换等比 `contain` 防畸变（`aspect_policy="auto"`）；自动测出主色板、水平带、垂直列、侧边栏/多卡片 `panel_regions` 各自子横带及 2D 局部背景取框，生成内联刻度图 `annotated_ruler.png`。
  - **任意视觉元素无损裁片 → 原生 `GraphicsView`**：新增 `submit(artifact="crops")`，支持将小图标/Logo 或大块 P&ID 工艺流程图、储罐/管道/仪表盘简图无损裁片到 `assets/*.png`，HTML 中 `<img src="assets/...">` 在编译时自动映射为原生 `graphics_view` 并随 `.hmiproj` 重建入库 `images/`。
  - **无头 Edge CDP 像素 Diff 硬门禁**：`submit(artifact="html")` 自动以精确目标分辨率截图，输出「原图 | HTML 渲染 | 差异热力图」三联内联对比图与 8×6 网格根因诊断；偏差超阈值时阻断 `compile` 并引导逐轮纠偏。
- **离线重建、HTML 导入器、Ardot 拆壳与模拟器主窗 6 项核心修复**：
  - **离线圆角/边框文本自动展开（`serialize.py`、`widget_pass.py`）**：`expand_styled_text=True` 将带圆角/边框的 `text` 自动拆为底层 `RectItem` + 上层透明 `TextField`，根治离线 `.hmiproj` 裸方块与底栏圆角露边。
  - **HTML 导入器高保真增强（`dom_collector.py`、`html_stitch.py`、`mapper.py`）**：用 `Range.getBoundingClientRect()` 修复混合文本+子元素容器丢字；推导 Flexbox/Grid 居中对齐；增强 `cursor: pointer`/按钮类名识别为原生 `button`；纯数值 `<input>` 自动升级为 `number_field`。
  - **Ardot 小树包装与模拟器主窗精准选窗（`vector_tree.py`、`session.py`、`runtime/simulator.py`）**：兼容 `{"success": true, "data": {"nodes": [...]}}` 与 `{"_text": "...url..."}` 拆壳；`HMISimulator` 选窗改为按真实 Win32 窗口标题排除 `HMISimulator` 辅助变量表并优先锁定 `HMIRuntime` 主画面窗（适配任意 HMI 屏幕尺寸）。
  - 同步更新 MCP Server schema / 内联图逻辑、`SKILL.md` 及内置镜像，全量回归扩充至 **1,281 项**（含浅色表格、深色 SCADA 左栏、800×480 P&ID、异比例+黑边裁除等跨风格测试）。

## [0.7.0] - 2026-12-08

### 客户端无关设计稿强制导入状态机 `itp_import_session` 与多页真机验收修复
- **状态化引导导入引擎（`importers/session.py`、`app/import_session.py` 与 MCP `itp_import_session`）**：
  - 新增完全客户端无关的插件化设计导入状态机 `ImportSessionManager`（`ImportSessionAdapter` 协议，首版落地 `ArdotSessionAdapter`，原生预留 `pixso` / `figma` / `stitch` 扩展位），MCP Tools 总数扩充至 **27** 个，会话持久化到 `%LOCALAPPDATA%\itpeasy\import_sessions\`。
  - `start` 自动解析设计链接 `?node_id=...` 并生成唯一精确的 `next_required_call` 调用模板；`submit` 内置 HTTP(S) JSONL/JSON 自动下载（支持直接传 `url`、本地 `path` 或原样接收上游大结果摘要文本，彻底消除弱模型手抄/截断 JSON），自动展开 `"children": "..."` / `omitted` 截断子树、自动将 Ardot `PAGE` 根节点展开为逐容器 `capture_layout` 队列（`pending_layout_ids`）、自动补采 13 项线宽/虚线/圆角/透明/阴影视觉属性，并按需条件触发 `fetch_styles`。
  - `compile` 默认开启双硬门禁（`allow_incomplete=false` 拦截缺步/未展开节点、`strict_fidelity=true` 拦截缺失几何框节点），支持一键直出加密 `.hmiproj` 并可选触发隐形编译截屏验收（`ScreenSpec` 全程不经弱模型篡改）。
  - 增强 `importers/sources/vector_tree.py` 兼容扁平 `{id, x, y, width, height}` 与嵌套 `bounds` 两种布局格式，同步更新通用 `SKILL.md` 及其打包镜像与 `AGENTS.md`。
- **真实 4 画面 `1024×768` Ardot 工程全链路真机验收修复**：
  - **多页非起始画面文字补齐（`rebuild_parts/widget_pass.py`、`project/batch.py`、`project/write_screens.py`）**：离线 `--no-source` 重建阶段为全部画面的控件同步写入 `i18n` 表 `ClassName='ScreenScene'` 词条（覆盖 `text`/`onText`/`label`/`unitLabel`/`numUnit`、多态按钮/指示灯 `status_*` 与饼图 `colText*`），根治静默 `F5` 编译时非起始页在 `HMISimulator` 中文字全部空白的问题。
  - **隐形桌面模拟器点击激活修复（`runtime/simulator.py`）**：`post_click()` 投递鼠标消息前先发送 `WM_ACTIVATE(WA_ACTIVE)`，确保 Qt4 隐形 `HMISimulator` 窗口稳定响应按钮与底栏页签点击切屏且不抢前台焦点。
  - **`--no-source` 重建 `screen_key` 跳转目标注册（`rebuild_parts/navigation.py`）**：修复使用 `screen_key` 作为 `navigate_to` / `open_popup` 目标时触发 `BROKEN_NAV_TARGET` 导致导航按钮被跳过的问题。

## [0.6.0] - 2026-12-08

### 32 位 SQLite 桥常驻 Worker 35.3x 提速、报警高级配置与高频控件修复
- **32 位 SQLite 桥多层内容寻址缓存 + 常驻 JSONL stdio Worker（`backend/file/bridge_cache.py`）**：
  - 新增四层自动降级执行引擎：**Tier 0 常驻 32 位 `--worker` 进程**（热路径零 `CreateProcess`、零 CLR 冷启动、零临时文件读写，按 `(exe_path, vendor_dir)` 分桶复用，`atexit` + `stdin` EOF 自动退出杜绝孤儿进程，内置精确超时强杀与崩溃自愈）→ **Tier 1 内容寻址缓存 32 位 `.exe`**（`.NET Framework csc.exe /platform:x86` 一次编译原子发布，缓存损坏自愈）→ **Tier 2 32 位 PowerShell + 缓存 `.dll`** → **Tier 3 内存 `Add-Type` 兜底**。
  - 全量测试套件耗时从 `2416.9s`（40 分 17 秒）压缩至 **`~70s`（提速 35x）**；`paths.py` 新增 `get_cache_dir()`，`doctor.py` 新增 `csc_32_found` / `bridge_exe_cached` 诊断项。
- **报警高级配置全链路（`AlarmClassSpec`、`limit_tag`、`hmi_ack`/`plc_ack` 与运行态 `i18n` 补齐）**：
  - `ProjectSpec` 新增 `alarm_classes[]`（`AlarmClassSpec`），支持定制内置 `Errors` / `Warnings` / `System` 报警类的 `display_name`、`acknowledgment`、4 态配色（`c_color`/`cd_color`/`ca_color`/`cda_color`）与 3 态文案（`c_text`/`d_text`/`a_text`）；写入报警时自动为内置报警类补齐 `i18n` `DisplayName` 行，避免运行态报警类别列空白。
  - `AlarmSpec` 新增模拟量动态变量限值 `limit_tag`（与常量 `limit` 互斥，写入 `LimitValue="<TagId>#2"`）与离散量 `hmi_ack_tag`/`hmi_ack_bit`、`plc_ack_tag`/`plc_ack_bit` 确认位（写入 `HMIAckTag`/`HMIAckBit`/`PLCAckTag`/`PLCAckBit`），并扩展模拟量数值类型至全部 8 类（含 `Int8`/`UInt8`/`UInt32`）及离散量 `Infotext`。
  - `eng_export.py` 新增 `export_alarm_classes` 并支持 `#2` 动态限值与确认位无损反读往返；`validator.py`、`capabilities.py`、`rebuild.py` 与 `app/file_ops.py` 同步打通。
- **高频控件修复与白盒快捷属性（`compiler/whitebox_props.py` & `rebuild_parts/qss_sync.py`）**：
  - **`NumberIOField`**：`decimals=0` 时自动清理默认 `.00` 后缀为纯整数掩码（如 `00000` / 按 `max_length` 生成 `0000`）；新增 `extra.number_format: "hex"` 自动配置 16 进制显示（`showMode=0`, `maxLength=4`, `decimals=0`, `text="0000"`）。
  - **`AlarmBar`**：支持 `bg_color`/`color`/`font_size`/`bold` 及 `extra.move_speed`/`move_direction`/`text_mode`/`auto_hide`/`time_sequence`/`is_topping`/`is_msec_time`，离线重建时自动同步工程 `qss` 表（UTF-16-BE `u32BE`）的 `#AlarmBarFrame` 配色规则。
  - **`TimerItem` & `TrendView`**：`timer` 支持 `extra.interval_ms`/`single_shot`；`trend_view` 扩充 `extra.x_mode`（`time`|`points`|`constant`）/`x_min`/`x_max`/`point_amount`/`time_interval`/`show_ruler`/`show_table`/`show_table_grid`/`show_x_axis`/`show_left_y_axis`/`show_right_y_axis`/`left_y_min`/`left_y_max` 等高频属性及前置校验。
  - 同步更新 `dsl/schema.py`、`SKILL.md`、`references/dsl_schema.md` 及其打包资产镜像。

## [0.5.0] - 2026-12-07

### 18 驱动 PLC 地址强校验、点表导入、动态显隐、图片资产、脚本审计与图表白盒接线
- **18 个原厂验证 PLC 驱动 + 按驱动寄存器地址前置校验与规范化（`dsl/plc_addresses.py`）**：
  - 驱动支持从 7 个扩充至全部 **18 个原厂验证驱动**（13 以太网 + 5 串口）：新增汇川 `H2u` / `H3uModbusTcp` / `H5uQlink` / `H5uQlinkTcp`、西门子 `S7-200 SMART(ETHERNET)`、欧姆龙 `FINS TCP`（`readCount` 支持至 246）、三菱 `FX3U` / `FX5U-ETHERNET(Binary/ASCII)` / `MelSec-Q\L(Binary/ASCII)`，并支持 `Int8`/`UInt8`/`UInt32` 标量类型与 `address_base=8`（Easy/H5U/FX5U 八进制 X/Y）。
  - `dsl/validator.py` 与 `backend/file/tags.py` 按驱动严格校验寄存器分区、上下界、位偏移与数据类型，前置拦截非法地址（如 Modbus 误写 `40001` 时给出 `4x 1` 修复提示）以及对只读 PLC 输入区（`1x`/`3x`/`X`/`I`）的写操作，并自动规范化为原厂可编译保存格式（如 `DB1.DBW0 -> DBW1 0`、`D100 -> D 100`、`X 10(oct) -> X 8`）与 `IsSwapHLByte`。
- **CSV / TSV / JSON PLC 点表一键导入（`dsl/point_table.py` & MCP `itp_import_point_table`）**：
  - 新增本地直跑 MCP Tool `itp_import_point_table`，支持中英文表头自动识别、`command`/`setpoint`/`feedback` 角色与只读输入保护、同连接地址去重，支持 `parse`、`merge_spec`（合入 `ProjectSpec` 并绑定控件）与 `apply_hmiproj`（无损写入加密 `.hmiproj` 副本）三种模式。
- **动态显隐动画（`visibility`）、自定义图片资产（`images/`）与编译后 `UserScripts.js` 审计**：
  - `WidgetSpec` 顶层新增 `visibility: {"tag", "min", "max", "inverted"}` 字段，编译器自动写入 `WidgetItemAnimation` / `ShapeItemAnimation` 的 `viEnabled`/`viStatus`/`viBottom`/`viTop`/`viTagId`，离线重建自动按变量名解析 `tag_id`。
  - `ProjectSpec` 新增 `images[]` 与 `backend/file/assets.py`，支持 Base64 / 本地路径图片（PNG/JPEG/BMP/GIF/SVG）魔数校验、防路径穿越与哈希碰撞保护并自动写入 `<out_dir>/images/`；控件 `extra.pixmapName` / `extra.iconName` 传本地路径时自动入库并改写为文件名。
  - `runtime/simulator.py` 新增 `audit_compiled_user_scripts`（编译完成及编译停滞时自动扫描 `obj/images/UserScripts.js` 拦截残留 `SmartTags(...)` 与非法 `JS_SmartTags(...) =` 左值）与纯标准库 `detect_viewport_offset_rgb`（自动识别 IT7000 等非对称模拟器外壳的精确画布原点）。
- **高级图表白盒接入编译器 + 实机验证同步修复多项缺陷**：
  - `backend/clipboard/compiler/widgets.py` 正式接入 `whitebox_charts.py`，支持 `pie_chart`（`extra.pie_channels`，按 Qt 顺序先写 `channelCount` 后写 `pieData`）、`xy_curve`（`extra.xy_channels`）、`dyn_curve`（`extra.dyn_segments`/`dyn_curve`）、`tag_monitor_view`（`extra.monitor_items`）与 `alarm_view`/`operation_record_view`（`extra.column_widths`），并在 `dsl/validator.py` 前置拦截 `PieChart` 绑定有符号/非数值变量。
  - 修复离线新建重建（无显式 `screen_id`）时 `rebuild_parts/event_pass.py` 漏写按钮/导航 `function` 事件行、带圆角/边框 `text` 在 `serialize.py` 中被双块拆分跳过，以及 `validate_project` 在 `ProjectSpec.tags[]` 已声明变量名时仍强迫语义动作填 `params.tag_id` 的 3 处实机缺陷。
  - 全面更新 `dsl/schema.py`、`SKILL.md` 及 `references/dsl_schema.md`（补齐 `itp_hmiproj_configure` 6 大子系统与 `itp_import_point_table` 精确样例）并同步打包镜像。

## [0.4.1] - 2026-12-07

### 离线一键“后台编译 → 隐形模拟器截屏”全闭环 & 底座 `i18n` 残留文案修复
- **隐形桌面自动编译（`compile_project_hidden` & `itp_hmiproj_verify(auto_compile=true)`）**：
  - 新增 `runtime/simulator.py` 的 `compile_project_hidden(...)`：在 Win32 `HiddenDesktop` 中以 `__COMPAT_LAYER=RunAsInvoker` 静默启动 `InoTouchPad.exe`，自动识别并确认旧版工程升级模态弹窗，通过 `PostMessageW(VK_F5)` 触发官方编译，待 `obj/*.sr` + `runtime.ini/db/bin` 齐全稳定后自动关闭编辑器并无缝进入 `HMISimulator.exe` 截屏验收（全程零弹窗、不抢前景鼠标；编译失败自动截回编辑器输出栏诊断图）。
  - `itp_hmiproj_verify` 新增 `auto_compile`、`force_compile` 与 `compile_timeout_s` 参数，并同步更新 `SKILL.md` 与打包镜像。
- **修复离线新建重建残留 `i18n` 文案缺陷**：
  - 修复 `rebuild_from_spec(source_project=None)` 清理旧画面时未同步清理 `i18n` 表中对应 `ScreenScene` 旧控件行的缺陷，彻底消除从官方样例底座新建工程时标题/按钮偶尔被旧多语言表覆写（如显示 `"确定"`/`"按钮"`）的问题。

## [0.4.0] - 2026-12-07

### 工业全栈子系统、QtScript 守卫与 `DB -> DSL -> DB` 完整闭环
- **QtScript 9 大原厂陷阱静态预检 + 脚本/调度器读写（`itp_lint_qtscript`）**：
  - 新增零依赖静态守卫 `dsl/script_lint.py` 与 MCP Tool `itp_lint_qtscript`，精准拦截汇川 Qt 4.8 QtScript 静默编译/运行期陷阱（`for (var i=...)`、ES6 语法、`Bit === 1` 严格比较、`SmartTags` 赋值陷阱、未声明变量、保留标识符冲突等）。
  - 新增 `backend/file/scripts.py`，支持 `ScriptList` 与 `Schedulers`（联动 `function(TableId=-1)`）读写，写库前自动执行静态预检。
- **历史数据记录、趋势通道与配方（`DataLogs` / `AlarmLogs` / `Trends` / `Recipes`）**：
  - 新增 `backend/file/history.py`（`DataLogs`/`AlarmLogs` + 联动更新 `Tags.DataLogId` 与 `AlarmClasses.LogId`）、`backend/file/trends.py`（4 种趋势类型 0/1/2/3 与 `TrendView` 通道联动）、`backend/file/recipes.py`（`RecipeList`/`Elements`/`DataRecords` 及 `u32BE + zlib(u16LE)` 原厂二进制编码）。
- **32 语种 `i18n` 批量管理 + 工程数据无损反读导出（`itp_hmiproj_i18n` & `itp_hmiproj_export` 升级）**：
  - 新增 `backend/file/i18n.py` 与 MCP Tool `itp_hmiproj_i18n`，支持 32 语种导出（自动关联画面/控件名）、缺漏审计与精准单列回填。
  - 新增 `backend/file/eng_export.py`，并接入 `itp_hmiproj_export`（默认 `include_engineering_data=true`），将已有 `.hmiproj` 的 `Connections`/`Tags`/`DiscreteAlarms`/`AnalogAlarms` 无损反读为 Canonical `ProjectSpec` 字典，彻底闭合 `DB -> DSL -> DB` 工程往返链路。
- **高级图表白盒编解码 + MQTT 工业物联网配置（`itp_hmiproj_configure`）**：
  - 新增 `backend/clipboard/whitebox_charts.py`，支持 `PieChart.pieData`、`XYCurve.xyChannelData`（level 0/1）、`DynCurve.dynCurveData`、`TagMonitorView.tagMonitorData` 与 `QList<int> columnWidths` 逐字节往返编解码。
  - 新增 `backend/file/mqtt.py`，支持 `PublishList`/`PublishEntry`/`SubscribeList`/`SubscribeEntry`/`IOTPublishList`/`IOTPublishEntry` 与 Broker XML（`PublishList(Id=-1)`）配置读写。
  - 新增一站式本地 MCP Tool `itp_hmiproj_configure`，单次原子事务读写上述全部工业子系统。

## [0.3.0] - 2026-12-07

### 工业工程数据底座、无损局部补丁与离线模拟器闭环（M0–M4）
- **M0 SQLite 临时明文工作副本快车道**：`NativeSqliteCodec` 新增 `open_working_db`、`decrypt_to_plain`、`encrypt_from_plain` 与 `verify_encrypted`，在临时隔离目录中支持 Python 原生 `sqlite3` 多表高速 BLOB 读写，回加密后自动校验文件头与 `PRAGMA integrity_check` 并原子落盘。
- **M1 工业工程数据底座（`Connections` + `Tags` + `Alarms` + 控件绑定）**：
  - `ProjectSpec` 新增 `connections[]`（汇川 H5U / Easy / AM600 以太网、Modbus TCP / RTU、西门子 S7-1200 / S7-1500）、`tags[]`（8 类标量：Bit / Word / Int16 / UInt16 / Int32 / Float / Double / String）与 `alarms[]`（离散量与模拟量报警）；
  - `WidgetSpec` 顶层新增 `tag` 语义字段，离线重建自动解析并写入控件 `tagId` 与变量类语义事件的 `%1` 参数引用，同步更新 `BackendCapabilities.engineering_data` 能力门禁。
- **M2 非破坏式外科手术局部修改（`itp_hmiproj_patch`）**：
  - 新增本地直跑 MCP Tool `itp_hmiproj_patch` 与 `backend/file/patch.py`，支持 10 类精准操作（`set_control_text`、`move_control`、`rename_screen`、`set_connection_ip`、`set_tag_start_value`、`update_tag_address`、`rename_tag`、`bind_control_tag`、`bind_screen_navigation`、`set_screen_bg_color`），改前/改后自动执行逐表逐控件 SHA-256 审计，确保未命中表与控件 100% 逐字节零改动。
- **M3 离线轨非提权启动与隐形桌面模拟器截屏验收（`itp_hmiproj_verify`）**：
  - 新增本地直跑 MCP Tool `itp_hmiproj_verify`、`runtime/launcher.py` 非提权启动（`__COMPAT_LAYER=RunAsInvoker`）与官方编译产物检查（`obj/*.sr`、`runtime.ini/db/bin`），以及 `runtime/simulator.py` Win32 `CreateDesktopW` 隐形桌面驱动 `HMISimulator.exe` + `PrintWindow` GDI 截屏 + 零依赖纯标准库 PNG 编码与帧差检测（不抢占用户前台与鼠标）。
- **M4 高频工业控件白盒编码与保真修复**：
  - 新增 `backend/clipboard/whitebox.py`，支持 `BitIndicator`/`WordIndicator`/`BitButton`/`WordButton` 的 `extra.states` 多态 `statusData` 编码、`RectItem` 的 `extra.state_colors` 变色及 `TrendView`/`Slider` 深色底板配色；
  - 修复带水平内边距的 `number_field` 离线重建双块告警（`serialize.py` 收敛为单块 `NumberIOField`，0 warning）；
  - Ardot / Figma 导入器支持带显式 `lineHeight` 的多行表格 `TEXT` 节点按行拆分为等距独立文本，并新增 `multiline_text_splits` 保真审计计数。
- **对外契约同步**：`dsl/schema.py`、`mcp_server/server.py`、`skills/itp-hmi-designer/` 及内置 `assets/skills/` 全量同步 v0.3 字段与工具。

## [0.2.0] - 2026-12-06

### 架构升级与可发布化（P32）
- **AI 客户端优先（AI-Client-First）**：MCP Server + Agent Skill 成为唯一对外产品主界面。
  - 新增 5 个离线/元数据 MCP 工具（`itp_doctor`、`itp_widget_schema`、`itp_hmiproj_info`、`itp_hmiproj_export`、`itp_hmiproj_rebuild`），无需启动桌面桥即可直接本地执行。
  - 新增 MCP `resources/list` 与 `resources/read` 能力，内置暴露 `itpeasy://docs/design-system`、`itpeasy://docs/qss-cookbook` 与 `itpeasy://docs/backend-capabilities`，纯 MCP 客户端同样可读取工业 HMI 设计规范。
  - `itp_apply_project` 新增 `inline_images` 策略（`summary` / `all` / `none`，默认 `summary` 最多内联 2 张截图），避免多页工程截图撑爆上下文。
  - 新增统一应用服务层（`src/itpeasy/app/`），并将 `check_capabilities()` 正式接入文件后端与剪贴板后端的执行前门禁。
- **零硬编码跨机运行与密钥合规**：
  - 移除源码中硬编码的 `.hmiproj` 密钥（`DEFAULT_SQLITE_KEY`）、安装路径（`DEFAULT_VENDOR_DIR`）与个人目录路径。
  - 新增标准用户运行期目录（`%LOCALAPPDATA%\itpeasy\`）与本地 `config.json`（支持 `ITP_SQLITE_KEY`、`ITP_VENDOR_DIR`、`ITP_PROTECTED_DIRS`、`ITP_DATA_DIR` 环境变量覆盖）。
  - 增强 Windows 注册表探测（支持 `DisplayIcon` / `UninstallString` 回退），自动识别任意盘符安装的 InoTouchPad 与 `sqlite3.dll`。
  - 升级 UIAccess 桌面桥宿主（`ItpEasyBridgeHost.cs`），支持已安装包通过 `python -m itpeasy bridge` 及虚拟环境 `PYTHONPATH` 脱离源码仓启动。
- **并发与安全加固**：
  - 将 Desktop Bridge 所有项目树与输入路由统一收口到 `BridgeController._lock` 串行执行，移除传输层中的 `ctypes` 直调。
  - `/api/click` 与 `/api/keys` 调试接口默认返回 `403 Forbidden`，仅在显式开启 `--enable-debug-input` 或 `ITP_BRIDGE_ENABLE_DEBUG_INPUT=1` 时启用。
  - 修复 P31-B 拆分后 `runtime/inputs.py` 缺失 `_KEY_NAMES` 导致的键盘序列发送异常。
- **依赖解环与打包工程化**：
  - 将 `ScreenKindSpec` 协议表下沉至零依赖的 `itpeasy.dsl.kinds`，彻底断开 `profiles -> backend -> dsl` 循环依赖，并将编译器从 `V1R7C03SPC2Adapter` 解耦至 `BaseProfileAdapter`。
  - 将 `skills/itp-hmi-designer` 与 UIAccess 安装模板内置进 `src/itpeasy/assets/` 随 wheel 分发。
  - 修正 `pyproject.toml` 可选依赖（`ocr`、`dev`），新增 MIT `LICENSE`、`MANIFEST.in` 与 GitHub Actions CI 工作流。

### 破坏性变更（Breaking Changes）
- **极简化 CLI（`itpeasy`）**：移除 20 多个面向人的业务子命令（`validate`、`apply`、`focus`、`screenshot`、`undo`、`screens`、`schema`、`import`、`hmiproj *` 等）；`itpeasy` 仅保留 3 个进程与自检入口（`mcp`、`bridge`、`doctor`），全部设计、导入与工程读写能力统一通过 MCP 工具和 `itpeasy.app` Python API 提供。
- **`.hmiproj` 数据库密钥外置**：不再内置默认密钥，需通过 `ITP_SQLITE_KEY` 环境变量或 `%LOCALAPPDATA%\itpeasy\config.json` 中的 `sqlite_key` 提供。
- **桌面桥裸键鼠路由默认关闭**：`POST /api/click` 与 `POST /api/keys` 默认返回 `403`，需启动参数 `--enable-debug-input` 方可开启。

## [0.1.0] - 2026-12-06
- 初始基线版本：Canonical HMI DSL v1.0、`V1R7C03SPC2` 协议适配（59 类控件）、Qt 4.8.6 剪贴板编译器、加密 `.hmiproj` 文件后端、Ardot/Figma/Stitch/HTML 七阶段导入器、Windows UIAccess 桌面桥与悬浮 HUD，以及 P30–P31 双执行后端架构拆分。
