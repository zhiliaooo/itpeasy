---
name: itp-hmi-designer
description: Design, inspect, validate, and build industrial HMI screens and multi-screen projects for Inovance InoTouchPad (ITP) via itpeasy MCP (offline .hmiproj file backend + live Desktop Bridge auto-paste & screenshot verification).
---

# ITP HMI Designer Skill

使用本 Skill 指导 AI 为 **汇川 InoTouchPad (ITP)** 设计、校验、修改并落地工业人机界面（HMI）。所有操作统一通过 **`itpeasy` MCP 工具**完成。

---

## 第 0 步：体检与自动选轨（必做）

1. **先做体检与路由规划**：调用 `itp_plan_backend(intent=..., project_path=..., project_name=...)`（必要时配合 `itp_doctor`）。
   - 检查 `itp.profile.status`：
     - `exact` / `family_fallback`：可继续；严格只使用支持目录中的控件，涉及原生高级控件或 `extra` 属性前**必须先调 `itp_widget_schema`** 核对合法属性名与枚举值，严禁猜测属性名。
     - `unsupported`：**严禁硬写剪贴板或工程文件**。引导用户在 ITP 中复制 1 个控件，再调用 `itp_probe_clipboard_version` 生成兼容性报告。
2. **新建工程必须先确认触摸屏型号**（不能只凭分辨率推断）：
   - 调用 `itp_list_device_models(series=..., resolution=...)` 读取本机厂商 `deviceType.xml` 的 57 个型号与分辨率；同分辨率通常对应多个型号。
   - `.hmiproj` 只存 `DeviceType` 整数，**不同型号即使分辨率相同也会写入不同 `DeviceType`**（已实测：`IT7150E(1024×768)=10`、`AP70X(1024×768)=13`）。
   - 新建时优先传 `device_model`：若该型号已通过 `itp_register_device_template(model=..., project_path=<ITP 手工创建的空白工程>)` 注册，引擎会自动用该型号模板作为底座并保留其 `DeviceType`；未注册时必须显式传 `device_type`，否则返回 `DEVICE_MODEL_NOT_CALIBRATED`。
   - `is_rotate=true` 表示竖屏；`canvas` 必须与该型号的横向或旋转分辨率一致。`itp_hmiproj_info` 会回读 `device_type` / `screen_size` / `is_rotate` / 候选型号。
3. **严格遵守双轨路由与自动降级规则**（由 `itp_plan_backend` 确定性判定）：

| 场景 | 默认轨道 | 说明与硬边界 |
| --- | --- | --- |
| **目标项目已在 InoTouchPad 中打开**（新增页面 / 追加控件 / 视觉微调） | **剪贴板轨（`clipboard`）** | 所见即所得自动贴入 + 截图验收 + `Ctrl+Z` 撤销。<br>**例外**：若需求是原地修改已有画面的旧控件（剪贴板不支持原地改），若文件轨就绪则改走文件轨生成新副本，否则提示用剪贴板新建一页替代。 |
| **目标项目未打开，或需要一个全新项目** | **文件轨（`file` / `.hmiproj`）** | 离线直接生成/修改安全副本，不抢桌面焦点；新建项目可省略 `base_project`，程序会自动复用本机 ITP 安装目录 `<vendor_dir>/examples/` 下的只读官方样例作为底座。 |
| **文件轨前置条件不满足**（如缺少本机 `sqlite3.dll` 或无可用底座） | **自动降级走剪贴板轨（`clipboard`）** | 绝不卡死；向用户说明降级原因（`downgrade_reason`），引导打开/新建工程后通过剪贴板轨落地（若无 UIAccess 则退回 `clipboard_only` 手动 `Ctrl+V`）。 |

---

## 性能工作流（必须遵守）

> 实测基线（6.4 MiB / 131 画面的现场工程）：30 次逐控件 `patch` 共 57.5 s，而一次 30 ops 仅 1.59 s（约 36×）；逐控件 `verify` 每次约 15.5 s；全工程 `rebuild`（125 画面）仅 1.775 s。性能靠**批处理**，不是靠单次调用常数优化。

1. **一个画面/一批控件只发一次写调用**：同一画面或同一批控件必须合并为一次 `itp_hmiproj_patch(ops=[...])`，或一次 `itp_apply_screen`。严禁按控件拆成多次工具调用；`ops` 按视觉 Z 轴顺序排列。失败时整批不生效（当前语义已如此），不要用逐条重试来试探。
2. **改完整批再 `verify` 一次**：禁止每改一处就调用 `itp_hmiproj_verify`；一批修改完成后只 verify 一次。只有需要视觉验收时才传 `run_simulator=true`，仅检查产物时传 `run_simulator=false`。
3. **整页/整工程重建优先 `itp_hmiproj_rebuild`**：需要整页或大量画面重建时用一次 `rebuild`，不要用 N 次 `patch` 拼出来。注意语义差异：rebuild 会清除/重建未列出的画面并改变 id，`allow_partial=true` 不得随手打开。
4. **大工程导出写文件而非内联**：`itp_hmiproj_export` 必须传 `out_spec_path` 且 `include_spec=false`；迭代期按 `screen_id` 只导出目标画面，并传 `include_engineering_data=false`，避免单次返回约 7.4 MB JSON。
5. **`copy_project_dir` 默认已是 true**：正常 `patch` 不要再显式传 `copy_project_dir=true`；也不要为了“更快”传 false——裸输出目录会让后续 `verify(auto_compile=true)` 等满 90 s 超时失败（实测 95.8 s）。
6. **先读现状，再一次生成完整 `ops`**：调用 `patch` 前先用 `itp_hmiproj_info` / `itp_hmiproj_export(screen_id=...)` 读取目标画面现状，在本地一次性生成完整 `ops` 列表并核对控件名/属性，再发起唯一一次写调用；禁止“改一个→看结果→再改一个”的逐次往返。

---

## 路径 A：离线 `.hmiproj` 工程读写工作流（优先用于改工程/批量多页）

前提：`itp_doctor` 返回 `file_backend.ready == true`（若提示缺少 `sqlite3.dll`，按返回的 `recommendations` 引导用户确认 ITP 安装目录或降级走剪贴板轨）。

1. **只读摸底**：调用 `itp_hmiproj_info(project_path)` 查看工程元信息与全部 5 类画面清单（`normal` / `template` / `popup` / `screen_in_screen` / `keyboard`），并读取变量清单（`tags_count` + `tags.names/items`，含 `tag_id`/`data_type`/`address`/`group_id`/`group_name`）。PLC 全局变量通常以全名 `Application.HMI.<短名>` 存储：`tag_query` 传入短名即可按后缀匹配（大小写不敏感），返回匹配到的完整名；大工程用 `tag_offset`/`tag_limit` 分页。
   - **`DevXml` 符号库、`TagsMapping` 与 PLC 符号 XML 同步（重要）**：对 `EIPTagsAccess` 等 `*TagsAccess` 符号通讯连接，PLC 导出的 `<Symbolconfiguration>` XML 存放在工程目录 `DevXml/<连接Id>.xml`，变量在首次绑定控件时才会写入 `.hmiproj` 的 `Tags` 与 `TagsMapping` 表。**`itp_hmiproj_info` 只列已入 `Tags` 表的变量，查不到不代表 PLC 没有该变量，严禁因此让用户回 ITP 手动添加变量**。
     - **更新 PLC 导出的最新 XML 并绑定新变量（跨端交接闭环）**：当 PLC 侧新增/修改了公开变量并导出最新 `<Symbolconfiguration>` XML（例如 `plc.<PLC名>.Application.xml`）时，在 `itp_hmiproj_patch` 的 `ops` 开头加入 `{"op": "sync_devxml", "xml_path": "<最新XML路径>", "connection": "<可选连接名或Id>", "symbols": ["<可选预导入符号>"]}`，随后在同一批 `ops` 里直接写 `bind_control_tag` 即可一次完成：校验并同步 `DevXml/<连接Id>.xml`、审计旧绑定是否缺失/改型、同步写入 `Tags` + `TagsMapping`（确保 ITP 打开/编译时保留新标签不裁剪）并完成控件绑定；若需要新增画面/控件并直接绑定最新 PLC 变量，可在 `itp_hmiproj_append` 中传 `devxml_path`（及可选 `devxml_connection`）一步完成同步与绑定。
     - 直接把完整符号名（如 `Application.g_Motor.astMotor[1].run`，短名有歧义时必须用完整名）传给 `bind_control_tag` 或 `bindings`/`tag_bindings`，工具会自动从 `DevXml/*.xml` 解析该符号、按对应连接和 `TagsTree` 变量组写入 `Tags` + `TagsMapping` 并完成绑定。
2. **小范围局部修改（优先使用，零破坏）**：如果只是修改已有工程里的少数控件文本/位置、删除旧控件、画面名/背景色、PLC 连接 IP、变量名称/地址/初始值、同步 PLC 符号 XML（`sync_devxml`）、或控件变量/跳页绑定，**优先调用 `itp_hmiproj_patch(project_path, out_path, ops=[...])`**；未命中的表与控件 100% 逐字节零改动，并自带修改前后 SHA-256 审计。`copy_project_dir` 默认 `true`，会把 `projectInfo.xml`、`version`、`iot.ini`、`alarmtable.db`、`logo.*`、`DevXml/images/fonts/plugins` 等编译资源一并复制到输出目录，可直接接 `verify(auto_compile=true)`；仅在明确只要裸 `.hmiproj` 时传 `false`。
   - 删除已有控件用 `{"op":"delete_control","screen":"画面名","control":"控件名"}`（同时清理其 ScreenScene i18n 与 function 事件，纳入审计），无需重建整工程，也不必把旧控件移到画布外。
   - `bind_control_tag` 支持 `write_tag_mode=2|3`（切换/点动）显式切换 `BitButton.writeTagMode`；已有 `writeTagMode=2`（切换型）的 `BitButton` 可直接改绑 Bit 变量，不再被“只允许模式 3”拒绝。
3. **整工程新建或大改（`ProjectSpec` + 重建）**：
   - 改已有工程先调 `itp_hmiproj_export(project_path, out_spec_path=...)` 导出 `ProjectSpec`（默认自动反读原工程的 `connections`/`tags`/`alarms` 工程数据表）与 `.provenance.json`；
   - `ProjectSpec` 支持完整工程数据表：`connections[]`（全部 **18 个原厂验证 PLC 驱动**：汇川 H5U/Easy/AM600/H3u/H2u/H5uQlink、Modbus TCP/RTU、西门子 S7-1200/1500/S7-200 SMART、欧姆龙 FINS TCP、三菱 FX3U/FX5U/MelSec-Q\L）、`tags[]`（11 类标量，**严格按驱动校验寄存器地址**，如 Modbus 必须用 `4x 1`/`0x 1` 而非 `40001`）、`alarm_classes[]`（定制内置 `Errors`/`Warnings`/`System` 4 态配色与 3 态文案）、`alarms[]`（离散/模拟报警，支持动态 `limit_tag` 与外部 PLC `hmi_ack_tag`/`plc_ack_tag` 确认位）、`images[]`（自定义图片资产，自动入库 `<out_dir>/images/`），并在控件顶层写 `tag: "<变量名>"` 与 `visibility: {"tag": "<变量名>", "min": 1, "max": 1, "inverted": false}` 自动解析 `tagId`；
   - **CSV/TSV/JSON 点表一键导入**：若现场直接给了 PLC 点表，先调 `itp_import_point_table(source=..., mode="parse"|"merge_spec"|"apply_hmiproj")` 自动校验 18 驱动地址、阻断对只读 PLC 输入区（`1x`/`3x`/`X`/`I`）的误写并批量绑定控件；`EIPTagsAccess` 等符号标签驱动按变量 `name` 判重（不按 `BOOL`/`LREAL` 等符号地址判重），可一次导入多个同类标签；
   - 先调 `itp_validate_project(project=..., backend="file")`，修正全部 `errors` 与 `capability_issues`，严禁盲目使用 13 类上下文依赖崩溃控件；
   - **选择触摸屏型号**：在 `ProjectSpec` 顶层写 `device_model`（型号名）、可选 `device_type`（ITP 整数）与 `is_rotate`（竖屏）。已注册模板的型号只写 `device_model` 即可；未注册时写 `device_type`。同分辨率不同型号的 `DeviceType` 不同，**不要用分辨率代替型号**；
   - 调用 `itp_hmiproj_rebuild(spec=..., out_dir=..., source_project=... 或 base_project=...)` 生成安全副本（引擎自动拒绝覆盖源工程与受保护安装目录）。**新建工程**的输出 `.hmiproj` 文件名、元数据 `Name` 与 `projectInfo.xml` 默认使用 `ProjectSpec.project_name`，不再沿用底座/模板文件名；可用 `project_name=<名字>` 显式覆盖。`source_project` 模式下源工程原本就存在的空画面（0 控件）会保留，不再报 `EMPTY_SCREEN_UNSUPPORTED`。
4. **高级工业子系统与多语言配置（按需）**：
   - **QtScript 脚本预检**：写脚本前先调 `itp_lint_qtscript(source=..., known_tags=...)` 拦截 9 大汇川原厂静默陷阱（`for (var i=...)`、ES6 语法、`Bit === 1` 等）；
   - **子系统读写**：调用 `itp_hmiproj_configure(project_path, action="read"|"write", ...)` 一站式配置 `scripts`/`schedulers`、`data_logs`/`alarm_logs`、`trends`、`recipes`、`mqtt`；
   - **32 语种多语言**：调用 `itp_hmiproj_i18n(project_path, action="export"|"audit"|"apply", ...)` 导出翻译、审计缺漏或精准回填单语种列。
5. **一键后台自动编译 + `UserScripts.js` 审计 + 隐形桌面模拟器截屏验收**：离线生成或修改完 `.hmiproj` 副本后，直接调用 `itp_hmiproj_verify(project_dir=..., auto_compile=true, force_compile=true)`，程序会自动在后台隐形桌面非提权拉起 `InoTouchPad.exe` 触发 `F5` 官方编译（自动确认旧版工程升级弹窗），并自动审计编译产物 `obj/images/UserScripts.js`（杜绝残留 `SmartTags(...)` 或非法 `JS_SmartTags(...) =` 左值），产物齐全后立即在隐形桌面运行 `HMISimulator.exe` 截屏并内联回传（全程不抢用户前台与鼠标）；若仅需检查已编译工程或点击交互回归，可传 `steps=[{"name": "...", "action": "click", "x": ..., "y": ...}]`。

---

## 路径 B：在线桌面桥实时画屏工作流（含视觉验收闭环）

前提：调用 `itp_get_environment` 检查 `auto_paste_ready`：
- 若 **InoTouchPad 尚未打开**（`windows == []`）：**直接调用 `itp_launch_itp(project_path=...)`** 由交互式桌面桥自动拉起 InoTouchPad 并等待窗口就绪，**不要让用户手工去点开 ITP**。
- `auto_paste_ready == true`：走全自动闭环（`mode: "auto_paste"`, `capture_screenshot: true`）。
- `false`（且非未打开原因，如无 UIAccess 桥）：退回 `mode: "clipboard_only"`，写完剪贴板后提示用户切回 ITP 按 `Ctrl+V`（若需全自动粘贴，引导用户运行一次 `itpeasy bridge install`）。

### 单画面闭环
1. **先校验**：调用 `itp_validate_screen(screen=..., backend="clipboard")`，修正全部 `errors` 与不合理的 `warnings`。
2. **再落屏**：调用 `itp_apply_screen`，正交组合：
   - `paste_scope`：`whole_screen`（通过工程树新建独立画面，带 `screen_name` / `bg_color` / 画面事件）或 `widgets`（在当前打开画布追加控件）。
   - `paste_strategy`：`batch`（默认整批高速粘贴）或 `widget_by_widget`（逐控件粘贴，前台切走自动安全中止）。
3. **有图必看**：检查返回的画布截图是否存在文字截断、越界或重叠；有问题先调用 `itp_undo` 发送 `Ctrl+Z`，修正后重新贴入。

### 多画面工程编排（模板 + 弹窗 + 导航）
1. 调用 `itp_list_screens` 查看当前工程已有画面 ID 与名称，避免重名。
2. 用 `ProjectSpec` 组织多页：
   - 公共顶栏/底栏抽入 `templates`（如 `screen_key: "main_chrome"`），业务页配 `"templates": ["main_chrome"]`。
   - 二次确认/参数面板放进 `popups`（独立较小画布，如 `480×260`），通过 `open_popup` / `close_popup: "self"` / `close_all_popups: true` 控制。
   - 页面切换通过 `navigate_to: "<screen_key>"` 或 `navigate_back: true`；`button` 编译为事件表 `ActivateScreen`，`bit_button` 默认编译为内建切屏。
3. 先调 `itp_validate_project(project=..., backend="clipboard")`，通过后再调 `itp_apply_project`（默认 `inline_images: "summary"` 最多内联 2 张截图防上下文爆仓，其余页通过返回路径或 `itp_open_screen` + `itp_capture_canvas` 按需抽查）。

### 修改已有现场工程（增量追加 / 局部补丁）
> **任何现场工程改动前必须整目录备份**：复制整个 HMI 项目文件夹（`.hmiproj` + `images/` + `fonts/` + `plugins/` + `projectInfo.xml`），禁止只备份单个 `.hmiproj`。
1. 先 `itp_hmiproj_info` 或 `itp_hmiproj_export(screen_id=...)` 确认目标画面名、现有控件与标签；需要删除旧控件时用 `itp_hmiproj_patch` 的 `delete_control`（勿移出画布代替）。
2. **加画面/加控件**用 `itp_hmiproj_append`（不要用 rebuild 整工程重建）：`action="screen"` 或 `action="widgets"`；旧行逐字节不变，自动写 i18n/图片/导航并支持 `tag_bindings`（`*TagsAccess` 连接下未入 `Tags` 的变量可直接写 `DevXml` 中完整符号名，自动入表并绑定）。
3. **改已有属性**用 `itp_hmiproj_patch`（文本/位置/删除控件/绑定/导航；`bind_control_tag` 可传 `write_tag_mode=2|3` 切换 `BitButton` 模式，并支持 `Tags` 缺失时自动从 `DevXml` 导入变量）。
4. 写入前若返回 `itp_open_warning`（目标工程正被 ITP 打开），先调用 `itp_close_itp(project_path=..., save=true)` 保存并关闭 ITP，再重试；返回 `ITP_PROJECT_OPEN` 硬门禁时必须关闭 ITP，或显式传 `acknowledge_itp_open=true`。
5. 输出是新的 `.hmiproj`；`itp_hmiproj_verify` 验收通过后，关闭 ITP、**备份整个原 HMI 项目文件夹**（`.hmiproj` + `images/` + `fonts/` + `plugins/` + `projectInfo.xml`），再把新 `.hmiproj` 覆盖回原 HMI 目录（`images/`、`fonts/`、`plugins/` 保留原位即可，无需复制到输出目录）。

---

## 工业 HMI 设计与 Canonical DSL 铁律

- **必读完整字段与全 59 类控件手册**：[dsl_schema.md](references/dsl_schema.md)（纯 MCP 客户端读取资源 `itpeasy://docs/dsl-schema`）、[hmi_design_system.md](references/hmi_design_system.md)（`itpeasy://docs/design-system`）、[qss_cookbook.md](references/qss_cookbook.md)（`itpeasy://docs/qss-cookbook`）。
- **每个控件的位置、尺寸与样式必须写在对象顶层（严禁嵌套或写错键名）**：
  - ✅ 正确顶层键：`type`、`x`、`y`、`width`、`height`（`line` 推荐 `x`/`y`/`x2`/`y2`）、`name`、`text`、`variant`、`font_size`、`bold`、`color`、`bg_color`、`border_color`、`border_width`、`border_style`、`border_radius`、`align`、`padding_x`/`padding_left`/`padding_right`、`tag`、`visibility`、`qss`、`extra`、`events`。
  - ✅ 多态指示灯 / 变色矩形 / 高级图表与高频控件快捷写法：`bit_indicator`/`word_indicator`/`bit_button`/`word_button` 传 `extra.states`，`rect`/`card` 传 `extra.state_colors` + `extra.state_tag`，`number_field` 设 `decimals: 0` 自动去 `.00` 掩码（`extra.number_format: "hex"` 切 16 进制），`alarm_bar` 传 `bg_color`/`color` + `extra.move_speed`/`move_direction`/`text_mode`/`auto_hide`（自动同步 `#AlarmBarFrame` QSS），`timer` 传 `extra.interval_ms`/`single_shot`，`trend_view` 传 `extra.x_mode`/`x_min`/`point_amount`/`show_ruler`/`show_table`，`pie_chart` 传 `extra.pie_channels`，`xy_curve` 传 `extra.xy_channels`，`dyn_curve` 传 `extra.dyn_segments`，`tag_monitor_view` 传 `extra.monitor_items`，`alarm_view`/`operation_record_view` 传 `extra.column_widths`。
  - ❌ 禁止误写：`kind`（用 `type`）、`left`/`top`/`w`/`h`/`pos`/`rect`/`bounds`/`geometry`（全部用顶层 `x`/`y`/`width`/`height`，绝不写进 `extra`）、`label`/`content`（用 `text`）、`background_color`（用 `bg_color`）、`text_color`（用 `color`）、`radius`（用 `border_radius`）、`font_weight`（用 `bold`）。
- **单页 `ScreenSpec` 最小黄金模板**（可直接照改）：
  ```json
  {
    "screen_name": "主控画面",
    "canvas": { "width": 1024, "height": 768 },
    "bg_color": "#E9EDF3",
    "widgets": [
      { "type": "card", "name": "card_1", "x": 16, "y": 72, "width": 480, "height": 200, "bg_color": "#FFFFFF", "border_color": "#D7DEE8", "border_width": 1, "border_radius": 10 },
      { "type": "text", "name": "lbl_1", "x": 32, "y": 88, "width": 200, "height": 32, "text": "线速度设定", "font_size": 16, "bold": true, "color": "#16283C", "bg_color": "transparent", "align": "left" },
      { "type": "number_field", "name": "num_1", "x": 32, "y": 132, "width": 160, "height": 40, "text": "320.0", "decimals": 1, "max_length": 6, "align": "right", "font_size": 15, "border_radius": 6 },
      { "type": "button", "name": "btn_1", "x": 32, "y": 196, "width": 140, "height": 48, "text": "启动", "variant": "primary", "font_size": 14, "bold": true, "border_radius": 8 }
    ]
  }
  ```
- 默认 `1024×768` 网格分区：顶栏 `y = 0..56`、业务区 `y = 68..692`、底部导航/主控区 `y = 704..768`；外边距 `16px`、卡片间距 `12~16px`、按钮触控尺寸 `≥ 88×44`（最小不低于 `44×40`）。
- **Z-order 渲染顺序**：`widgets` 数组中靠前的在底层、靠后的在顶层——**必须先放 `card` / `rect` 背景容器，再放容器内部的文字、数值域与按钮！**
- 需要使用非基础控件或 `extra` 高级原生属性时，先调用 `itp_widget_schema(kind=...)` 获取 `dsl_contract`（含可直接抄的 JSON 示例）与真实 Qt 属性名。

---

## 外部设计工具与图片复现工作流（Ardot / 位图截图 / Stitch / Figma / HTML）

当需求来自外部设计稿或界面截图时，**严禁看图手写 `ScreenSpec` JSON，严禁靠肉眼或残缺快照猜测坐标、尺寸、颜色、字号与圆角**，严格按以下规则执行：

> **控件类型确认门禁（强制）**：`compile` 若返回 `needs_user_input: true` / `WIDGET_TYPE_CONFIRMATION_REQUIRED`，说明引擎对部分节点的控件类型（按钮 vs 静态文本、数值输入 vs 只读显示）没有把握。**必须把 `questions[]` 中的候选项逐条向用户确认**（说明该控件的 `text`、`bbox`、`current_guess` 与 `recommended`），拿到答复后调用 `itp_import_session(action="submit", artifact="decisions", data={"decisions": [{"id": "q01", "hmi_type": "button"}, ...]})`，再重新 `compile`；只有用户明确表示「按推荐即可」时才可传 `accept_defaults=true` 一次放行，严禁自行替用户决定。

1. **腾讯 Ardot（强制使用步进状态机 `itp_import_session(source="ardot")`，禁止跳过）**：
   1. 调用 `itp_import_session(action="start", source="ardot", file_url=..., node_id=..., canvas="1024x768")` 启动会话。
   2. 进入确定性循环：**原样执行返回的 `next_required_call`** → 将设计工具返回的**完整结果或 JSONL 下载 URL 原样传给 `itp_import_session(action="submit", session_id=..., artifact=..., data=...)`**（`itpeasy` 会自动下载 HTTP JSONL、检测 `"children": "..."`/`omitted` 截断并给出下一批补采命令、若根节点为 `PAGE` 则自动展开为逐容器 `capture_layout` 队列、自动检测 `styleId` 引用并要求补采 `fetch_styles`），直到返回 `ready_to_compile: true`。
   3. 调用 `itp_import_session(action="compile", session_id=..., out_hmiproj_dir=..., verify=true)`：**由引擎强制校验完整性与几何保真度**，直接产出 `spec.json` 并一键完成离线 `.hmiproj` 重建与隐形桌面编译截屏验收（全程禁止手工修改或重写 `ScreenSpec` 坐标）。
2. **位图截图 / 图片复现 HMI（强制使用步进状态机 `itp_import_session(source="image")`，禁止跳步或瞎猜）**：
   1. **目标屏分辨率门禁**：调用 `itp_import_session(action="start", source="image", image_path=...)`（仅在用户已明确说明目标分辨率时才传 `canvas`，未明确时**必须省略 `canvas`**）。若原图并非标准 ITP 分辨率，工具会返回 `needs_user_input: true` / `CANVAS_SIZE_REQUIRED` 与推荐候选——**必须先向用户确认目标 HMI 分辨率**，严禁私自默认 `1024x768`。
   2. **先看量尺再裁图形**：会话启动后程序会自动裁除截图外围纯色黑边/白边（`auto_trim_margins=true`）、在原图与目标屏纵横比差异 >6% 时自动等比 `contain` 防畸变，并输出带像素刻度的 `annotated_ruler.png`（内联图片）与 `layout_blueprint`（含 `horizontal_bands`、`vertical_columns`、适用于侧边栏/多卡片仪表盘的 `panel_regions`、`detected_boxes` 与 `palette`）。若原图含**任何非标准视觉元素**——无论是小图标/Logo，还是复杂的 P&ID 工艺流程图、管道/储罐/机台简图、非标仪表盘——**先调用 `itp_import_session(action="submit", session_id=..., artifact="crops", data=[{name, x, y, width, height}, ...])`** 无损裁片到 `assets/<name>.png`，在 HTML 中用 `<img src="assets/<name>.png">` 作为底层 `GraphicsView`，再在上方叠加原生可交互 `<button>` / `<input>` / 指示灯（严禁瞎编 SVG）。
   3. **像素 Diff 硬门禁闭环**：严格按 `layout_blueprint` 量出的横带、分栏、子面板高度与色板编写精确目标尺寸的 HTML（按钮用 `<button>`，数字设定输入框用 `<input value="...">` 会自动映射为原生 `number_field`，纯文本输入标 `data-hmi-type="string_field"`），调用 `itp_import_session(action="submit", session_id=..., artifact="html", data=...)`。引擎会自动用无头浏览器渲染精确尺寸截图，生成「原图 | HTML 渲染 | 差异热力图」三联对比图并计算全局及分块差异；若 `ready_to_compile: false`，必须对照热力图与 `worst_regions` 诊断修正 HTML 并重新 `submit(artifact="html")`，直到通过像素门禁。
   4. **一键编译落地与仿真验收**：门禁通过后调用 `itp_import_session(action="compile", session_id=..., out_hmiproj_dir=..., verify=true)`，自动走确定性 HTML 导入器转 DSL、重建加密 `.hmiproj` 并拉起隐形桌面 `HMIRuntime` 截屏验收。
3. **Google Stitch / HTML+Tailwind / Figma（走 `itp_import_design` 7 阶段管线）**：
   - **Google Stitch / HTML+Tailwind**：若 Stitch `get_screen` 只返回了远程 `htmlCode.downloadUrl`，先下载完整 HTML/ZIP 到本地；保持 `use_browser: true`（启用本机 Edge/Chrome 无头渲染提取精确像素位置、字号、四角圆角、半透明色混合与渐变主色），严禁在有浏览器时关掉 `use_browser`。
   - **Figma**：传入完整节点树 JSON（含 `absoluteBoundingBox`、`fills`/`strokes`/`cornerRadius`/`rectangleCornerRadii`），若有共享样式一并传入 `styles`。
   - 运行 `itp_import_design`（默认 `fit_mode: "strict"` 画布尺寸门禁），检查 `extract_ir.summary.fidelity` 与 `warnings`，确认无截断、无静态退化后再交给 `itp_hmiproj_rebuild` 或 `itp_apply_screen` 落地并验收。

## 参考文档

- Canonical DSL v1.0 全字段与 59 类控件手册：[dsl_schema.md](references/dsl_schema.md)
- 工业 HMI 视觉与网格规范：[hmi_design_system.md](references/hmi_design_system.md)
- ITP Qt QSS 实战速查表：[qss_cookbook.md](references/qss_cookbook.md)
