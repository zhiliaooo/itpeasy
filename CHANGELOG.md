# 更新日志（Changelog）

本文档记录 `itpeasy` 每个版本的重要变更。

## [0.7.12] - 2026-12-28

### 隐藏编译单核亲和性抑制原厂竞态闪退与进程闪退自动重试
- **隐藏编译默认绑定单核亲和性**（`runtime/simulator.py`）：在 `_kernel32()` 补充 64 位安全的 `SetProcessAffinityMask` 绑定与 `_Win32Process.set_affinity_mask`，`compile_project_hidden` 新增 `single_core_affinity=True`（默认开启），启动隐藏 `InoTouchPad.exe` 后自动绑定 CPU 0，抑制汇川 ITP（VC2008 / `msvcr90.dll`）在多线程编译多个 `TrendView` 画面时因 `ScreenModule.DLL+0x42c929` 局部 `static QMutex` 非线程安全初始化引发的 `0xC0000005`（`QtCore4.dll+0xb81e`）闪退。
- **进程异常退出秒检与自动重试**（`runtime/simulator.py`）：`compile_project_hidden` 新增 `max_crash_retries=2`，在窗口等待、发送 `F5` 前及编译轮询期间持续检测 `process.poll()`；进程提前闪退时立刻中止等待（不再等满静止门限或超时）并在新 `HiddenDesktop` 上重试，重试保留前一次已落盘的部分 `obj/*.sr`；重试耗尽时返回格式化十六进制退出码（如 `0xC0000005`），`CompileVerifyResult` 新增 `attempts` 与 `crash_retries` 字段。
- **回归测试**（`tests/test_simulator.py`）：新增 `TestCompileAffinityAndCrashRetry` 5 项单测，覆盖单核亲和性默认开启/关闭、编译中途 `0xC0000005` 闪退秒检重试并保留部分 `.sr`、重试耗尽报错格式、窗口就绪前闪退重试与 `_Win32Process.set_affinity_mask` Win32 调用。

## [0.7.11] - 2026-12-27

### PLC `<Symbolconfiguration>` XML 同步闭环、`TagsMapping` 写入与编译侧车修复
- **修复 `*TagsAccess` 符号标签缺少 `TagsMapping` 导致 ITP 打开时裁剪标签的根因**（`backend/file/devxml.py`、`patch.py`、`append.py`）：`ensure_devxml_tag` 与 `append._write_pending_devxml_tags` 写入 `Tags` 时同步插入配套 `TagsMapping` 行（`Id`/`TagId > 1000000`/`Name`/`GroupId`），并纳入 `patch` 的 `touched_tables` SHA-256 审计；InoTouchPad 打开与编译工程后会保留新标签并自动对齐 `TagsMapping.TagId`。
- **新增 `sync_devxml` 局部同步操作与 `append(devxml_path=...)`**（`backend/file/devxml.py`、`patch.py`、`append.py`、`app/file_ops.py`、`mcp_server/server.py`）：
  - `itp_hmiproj_patch` 新增 `sync_devxml` 操作：校验外部 PLC `<Symbolconfiguration>` XML、解析目标 `*TagsAccess` 连接、审计目标符号变量组内既有 HMI 标签的缺失/类型变化（跳过无关自定义变量组与结构体成员，支持 `fail_on_missing_tags` 门禁与 `symbols[]` 预导入），同一批 `ops` 中后续 `bind_control_tag` 可立刻绑定新 XML 中的新增变量，且仅在数据库审计通过后原子更新 `<out_dir>/DevXml/<连接Id>.xml`。
  - `itp_hmiproj_append` 新增可选 `devxml_path` / `devxml_connection`，支持追加画面或控件时一步同步最新符号 XML 并直接绑定新增变量。
- **增强 `DevXml` 类型解析**（`backend/file/devxml.py`）：支持 `Enum`（`typeclass="Enum"` 按 `basetype` 映射为标量，不再误展开枚举字面量）、`WSTRING(n)`、`<ArrayDim>` 数组维度以及二维数组 `ArrayCount`（如 `'1,4'`）。
- **修复 `patch` 顶层编译侧车漏拷与 `append` Windows 发布锁冲突**：
  - `patch._copy_project_sidecars` 补齐工程根目录 `version`、`iot.ini`、`alarmtable.db`（配合 `projectInfo.xml`、`logo.*` 与资源目录），确保补丁输出目录可直接由官方编译器快速打包 `runtime.bin`。
  - `append._publish_project` 针对 Windows 下 `os.replace(staging, out_dir)` 偶发 `[WinError 5] 拒绝访问` 增加重试与安全兜底拷贝替换路径。
- **文档与回归测试**：同步更新 `skills/itp-hmi-designer/SKILL.md` 及其打包镜像与 MCP schema；扩充 `tests/test_hmiproj_devxml_ops.py` 覆盖 `TagsMapping` 写入审计、`sync_devxml` + `bind_control_tag` 批处理、缺失标签门禁、Enum/`WSTRING`/`<ArrayDim>`/2D `ArrayCount`、顶层侧车复制、`append(devxml_path)` 与 `PermissionError` 兜底。

## [0.7.10] - 2026-12-24

### `DevXml` 符号库自动导入、控件删除与符号点表修复
- **`DevXml` 符号库解析**（新增 `backend/file/devxml.py`）：解析工程目录 `DevXml/<连接Id>.xml` 的 CODESYS 风格符号 XML（基础类型、数组、结构体叶子），按符号名解析为 `TagSpec`，并从连接 `Connections.TagsTree` 读取对应变量组。面向 `EIPTagsAccess` / `*TagsAccess` 符号通讯连接——PLC XML 导入后变量先落在符号库、首次绑定控件才会写入 `Tags` 表，`itp_hmiproj_info` 因此查不到。
- **`patch` 与 `append` 自动入表绑定**（`backend/file/patch.py`、`backend/file/append.py`）：`bind_control_tag` 与 `append` 的 `bindings`/`tag_bindings` 在 `Tags` 表缺失时自动从 `DevXml` 解析完整符号名、写入 `Tags` 行（新增 `tags.build_tag_row_values` 构造行值）并完成控件绑定；短名有歧义时要求完整名。`itp_hmiproj_append` 不再限制为“从不创建变量”（仅 `*TagsAccess` 符号连接生效）。
- **`delete_control` 局部删除控件**（`backend/file/patch.py`）：新增 op `{"op":"delete_control","screen":...,"control":...}`，删除单个控件行并同步清理其 ScreenScene i18n 与 function 事件、Group `childIds` 引用，纳入修改前后 SHA-256 审计，无需重建整工程或把旧控件移出画布。
- **`bind_control_tag` 支持 `write_tag_mode`**：可显式传 `write_tag_mode=2|3` 切换 `BitButton.writeTagMode`（切换型/点动型）；已是 `writeTagMode=2` 的切换型按钮可直接改绑 Bit 变量，不再被“只允许模式 3”拒绝；未显式切换时导航模式仍按原规则拒绝。
- **符号点表按变量名判重**（`dsl/point_table.py`）：`EIPTagsAccess` 等符号标签驱动的地址是 `BOOL`/`LREAL` 等类型符号，同一类型多变量不再被判为重复地址；唯一性按变量 `name` 校验，`mode="apply_hmiproj"` 可一次写入多个同类符号变量。
- **重建保留源工程空画面**（`app/file_ops.py`）：`itp_hmiproj_rebuild` 的 `source_project` 模式允许源工程原本就存在的 0 控件画面，不再报 `EMPTY_SCREEN_UNSUPPORTED`；新建的空画面仍会被拒绝。
- **文档与工具说明**：`skills/itp-hmi-designer/SKILL.md` 与 `src/itpeasy/assets/skills/itp-hmi-designer/SKILL.md` 双镜像同步补充 `DevXml` 与 `Tags` 的区别、`delete_control` 与 `write_tag_mode` 用法；`itp_hmiproj_patch`/`itp_hmiproj_append`/`itp_import_point_table` 的 MCP 描述同步更新。
- **回归测试**：新增 `tests/test_hmiproj_devxml_ops.py` 9 项（`DevXml` 自动导入与切换模式、显式切换 `write_tag_mode`、未显式切换仍拒绝、`delete_control` 清理与审计、符号点表多 BOOL 不误判重复与写入、`append` 导入 `DevXml`、源工程空画面保留与新空画面仍拒绝）。全量 `unittest discover` **1,468 项通过、1 项平台跳过、0 失败（100.844s）**。

## [0.7.9] - 2026-12-12

### 变量查询修复：短名/全名互查、`info` 变量清单与 `TagList` 组映射
- **缺陷**：`itp_hmiproj_info` 只返回工程元信息与画面清单，不返回变量表，按变量名排查时必然看不到；PLC 全局变量在 `Tags.Name` 中存为全名 `Application.HMI.<短名>`，而 `patch`/`append`/报警与导出校验按短名精确匹配，导致短名命中 0/30；`write_tags` 还把 `GroupId` 硬编码为 `2`，既不读 `TagList` 也不保留现场分组（如 `标签变量组_301`）。
- **查询解析**（`backend/file/tags.py`）：新增 `tag_name_matches` / `match_tag_names` / `resolve_tag_name`，大小写不敏感；全名精确优先，短名按 `.` 后缀匹配，短名省略数组下标时也匹配 `name[1]`；同名短名多义时报错并列出候选。`rewrite_tag_refs_in_text` 的 `%1` 引用同步支持短名。
- **`itp_hmiproj_info` 变量清单**（`app/file_ops.py`、`mcp_server/server.py`）：新增 `include_tags`（默认 `true`）、`tag_query`（短名/全名过滤）、`tag_offset` / `tag_limit`（默认 200，避免万级变量撑大响应）。返回顶层 `tags_count` 与 `tags` 对象：`count`（正数变量总数）、`matched`/`returned`/`truncated`、`names[]`、`items[]`（`name`/`tag_id`/`data_type`/`address`/`group_id`/`group_name`）与 `groups[]`（组名 + 变量数）。读取走只读工作副本，不改源工程。
- **`TagList` 组映射**：新增 `tag_group_names` / `default_tag_group_id` / `resolve_tag_group_id`；`itp_hmiproj_export` 的 `tags[]` 增加 `group_id`/`group_name`/`group`，组缺失时 `group_name=null` 并告警；`TagSpec` 新增可选 `group`（组名或正整数 `TagList.Id`），点表 CSV/JSON 同步支持“组/变量组”列。
- **写入保留分组**：`write_tags` 更新时保留原 `GroupId`；`group` 显式指定时按名称/Id 解析；新变量未指定时优先 `TagList.Id=2`，否则第一个正数组，无 `TagList` 时保持 `2`，并通过 `notes` 记录默认组决策；组不存在时降级到默认组并记录。短名写入会更新已有的全名行而不是新建重复行。
- **短名绑定贯穿**：`patch` 的标签操作（初始值/地址/重命名/控件绑定）与 `append` 的 `tag_bindings`、报警标签解析均接受短名并回落到完整名；`write_tags` 返回同时包含声明名与匹配到的完整名键。
- **回归测试**：新增 `tests/test_hmiproj_tag_lookup.py` 18 项（短名/全名/大小写/数组/多义、info 清单与分页、`TagList` 组名、导出组字段、写入保留组、显式组、默认组、组缺失降级、无 `TagList` 降级）。全量 `unittest discover` **1,459 项通过、1 项平台跳过、0 失败（84.052s）**。

## [0.7.8] - 2026-12-11

### 离线导出补齐控件变量名绑定（`tag`）与未解析告警
- **缺陷**：`itp_hmiproj_export` / `HmiprojExporter` 导出的控件只有原生 `tag_id`（`Tags.Id`），`tag` 恒为 `null`；`tags[]` 条目也不带 Id，外部无法把 `tag_id` join 回变量名。
- **修复**（`backend/file/export/reader.py`、`widgets.py`、`projector.py`、`exporter.py`、`app/file_ops.py`）：新增只读 `Tags.Id → Name` 查询，投影时对 `tag_id > 0` 且能解析到非空 `Tags.Name` 的控件回填 `WidgetSpec.tag = 变量名`，`tag_id` 原样保留；`tag_id` 为 `-1/0`、Tags 行缺失或名为空时保持 `tag=null`，绝不臆造名字。`tags[]` 字段契约与 `TagSpec` 模型均未改动。
- **覆盖范围**：`screen_id` 单屏导出始终回填（ScreenSpec 不携带 `tags[]`）；整工程导出在 `include_engineering_data=true` 且工程数据导出成功时回填，并按实际写入 `tags[]` 的变量名过滤，保证 `tag` 一定能 join 回同文件变量表。`include_engineering_data=false` 时保持 `tag=null` + `tag_id`，避免产出会被 `validate_project` 判为 `UNKNOWN_WIDGET_TAG` 的自相矛盾 `ProjectSpec`。
- **未解析统计**：导出报告新增 warning `TAG_ID_UNRESOLVED`（每屏一条，列出无法解析的 `tagId`），仅在本次实际尝试解析时产生。
- **只读保证**：取名统一走 `codec.query`（原生桥 `read_only=True`），单屏导出与整工程导出的新增查询都不会打开写事务或改动源工程。
- **重构**：`_build_widget` 与 `ENVELOPE_PROPERTY_KEYS` 从 `projector.py` 迁入新模块 `export/widgets.py`（包根 `ENVELOPE_PROPERTY_KEYS` 公共命名保持不变），`projector.py` 保持 800 行上限内；`tests/test_export_split.py` 模块清单同步加入 `widgets`。
- **回归测试**：新增 `tests/test_hmiproj_export.py::TestWidgetTagNameBackfill` 6 项（单屏/整工程回填、未解析与 `-1` 保持 null、`include_engineering_data` 开/关、`read_tag_names` 过滤 `<Undefined>`/空名）。全量 `unittest discover` **1,441 项通过、1 项平台跳过、0 失败（94.655s）**。

## [0.7.7] - 2026-12-11

### 性能优化第三批：编译/模拟器固定等待调优与「同一工程文件」单实例门禁
- **隐藏编译固定等待缩短**（`src/itpeasy/runtime/simulator.py`）：F5 前等待 `sleep(min(1.5, poll_interval_s*3.0))` → `sleep(min(0.5, poll_interval_s*3.0))`（默认轮询 0.25s 时实际 0.5s）；`stable_seconds` 1.6 → 0.8；`poll_interval_s` 0.5 → 0.25。`stale_script_check_seconds=12.0`、`partial_output_stale_seconds=20.0` 与 `compile_timeout_s=90.0` 均**保持不变**，慢机持续写 `.sr` 仍会重置静止计时，不会被误杀。
- **模拟器固定等待缩短**（`run_simulator_verification`）：`settle_seconds` 3.5 → 2.0、`window_poll_interval_s` 0.4 → 0.2；`app/file_ops.verify_hmiproj_simulator` 的 `settle_seconds` 默认值与 MCP `itp_hmiproj_verify` schema/dispatch 默认值同步为 2.0，避免 MCP 入口继续显式传 3.5。`include_spec` 内联与 export 默认行为未改。
- **ITP 门禁从「全局进程」收窄为「同一工程文件」**：`compile_project_hidden` 不再因为机器上存在任意 `InoTouchPad.exe` 就阻断，改用新增的 `runtime.window.find_exact_project_windows()`：按规范化绝对路径与 `Path.samefile` 匹配窗口标题，只有**目标 `.hmiproj` 本身已在 ITP 中打开**时才 `blocked` 并返回 `itp_open` + `itp_close_itp` 建议；不同工程文件（含临时副本）一律放行。旧的按文件名兜底匹配不再用于此门禁，同名不同目录不会误判。
- **回归测试先行**：新增 12 项（`tests/test_simulator.py`）：5 项注入 `sleep_fn`/单调时钟验证 F5 门限 ≤0.5s 且 F5 送达、产物持续写 1.1s 时稳定窗口被每次变更重置、`verify` 默认 settle ≤2.0、缩短 settle 后截图非空；3 项验证同工程 blocked / 不同工程放行 / 无 ITP 放行；5 项验证精确窗口匹配（同路径命中、同名不同目录不命中、反斜杠/大小写变体命中、标题相同但非 ITP 进程不命中、无窗口不命中）。全量 `unittest discover` **1435 项通过（1 项平台跳过，0 失败，96.27s）**。真实窗口验证：PID 48264/16968 分别命中各自打开的工程，临时副本（同名不同目录）返回空匹配。
- **真实模拟器前后实测（HMISimulator，非 ITP 编译）**：现场工程整目录只读副本（含完整 `runtime-bundle`）上，新参数 `settle=2.0 / window_poll=0.2` 两轮 **3.276s / 2.981s**，旧参数 `settle=3.5 / window_poll=0.4` 两轮 **4.500s / 4.509s**（约省 1.37s，30%）。四张 `initial.png` 均为 1224×981、106,009 B、非零像素比例 0.8367，像素哈希完全一致（`ffbe95aeee2c63b3…`），目视确认为现场 HMI 启动画面（大华华创“高速数字分切机”）；证据目录 `%TEMP%\itpeasy_perf3\sim_new1\sim_new2\sim_old1\sim_old2`。这是 `HMISimulator` 首屏截图证据，不等价于全画面/交互视觉验收。
- **真实隐藏编译实测（部分）**：现场工程整目录副本在目标文件与 PID 48264 打开的客户参考工程不同时，新参数成功编译 **8.589s**（内部 8.412s），`status=compiled`、**121 个 `.sr`**、`runtime-bundle` 完整、资源进包校验通过、`UserScripts.js` 审计通过；编译后 PID 48264 仍存活且响应，无残留隐藏 ITP。该次运行证明 F5 确实触发且产物完整。
- **未完成项（环境阻塞，如实记录）**：随后同一台机器上的隐藏编译连续 45s 停在 InoTouchPad **主页**、不加载命令行工程，进程存活但窗口标题始终为 `InoTouchPad`；带进程/窗口/截图跟踪确认该阻塞发生在窗口就绪前、F5 尚未发送，**与缩短后的等待常量无关**。当前运行环境为：用户已打开 **两个高完整性** `InoTouchPad.exe`（PID 48264 自 03:54 打开客户参考工程，RID 12288；PID 16968 于 11:17 由 explorer.exe 打开 owner 正在编辑的正式现场工程，RID 12288），本 worker 为中等完整性（RID 8192），隐藏非提权实例可能无法并行加载自己的工程。本次决定**不关闭任何可见 ITP**；**编译前后耗时对比、官方示例/裸目录失败路径回归待 owner 关闭可见 ITP 后补测**，不得据此声称多工程编译验收通过。
- **收益推算（非实测，依据 perf_report §1.1/§4.1/§4.3 基线）**：隐藏编译 9.2–10.7s → 约 **7.2–8.9s**（F5 前省 ~1.0s、稳定确认省 ~0.8s、轮询粒度减半再省 0–0.25s）；模拟器 5.35s → 实测约 **3.0–3.3s**；单次 `verify(compile+simulator)` 15.5s → 推算约 **11.0–12.7s**。若官方示例上 `stable_seconds=0.8` 不稳定，回退到能稳定通过的最小值并记录。

### 性能工作流固化与 MCP 调用参数摘要
- **Skill 新增「性能工作流（必须遵守）」**：`skills/itp-hmi-designer/SKILL.md` 与 `src/itpeasy/assets/skills/itp-hmi-designer/SKILL.md` 双镜像逐字节一致，写死六条规则：一个画面/一批控件只发一次 `itp_hmiproj_patch(ops=[...])` 或一次 `itp_apply_screen`；改完整批再 `verify` 一次；整页重建优先 `itp_hmiproj_rebuild`；大工程导出用 `out_spec_path` + `include_spec=false` 并按 `screen_id` 迭代；`copy_project_dir` 默认 true 不得传 false；先读现状再一次性生成完整 `ops`。
- **AGENTS.md 同步硬规则**：新增「性能与 MCP 调用批量化」章节，禁止逐控件写调用与逐处 verify，并明确 rebuild 语义（清除未列出画面、改变 id）与 `allow_partial` 使用边界。
- **MCP `tools/call` 参数摘要**：每行 `mcp_tool_call` 结构化 stderr JSON 新增 `arg_summary`，包含 `ops_count`（patch）、`auto_compile`、`force_compile`、`run_simulator`、`copy_project_dir`、`screen_id`、`include_spec`、`include_engineering_data`、`has_out_spec_path`、`spec_source` 与 `widgets_count`/`screens_count`/`steps_count` 等白名单标量/计数；不记录完整 `spec`/`screen`/`project`、客户路径或图片数据，JSON-RPC 结果结构不变。
- **回归测试**：扩展 `tests/test_mcp_tool_timing.py`（`arg_summary` 字段、patch `ops_count`、verify/export 标量、超大内联对象不泄露、代理路径同样记录）；Skill 双镜像一致性继续由既有打包测试锁定。另将两个编译早期中止测试注入 `running_process_detector=lambda: []`，避免机器上已打开现场 ITP 时被单实例门禁误拦（门禁本身另由 `test_runtime_compile_guard.py` 覆盖）。

### 触摸屏型号选择：设备目录、显式 `DeviceType` 与型号模板库
- **实测确认 `DeviceType` 按型号区分**：同为 `1024×768`，`IT7150E` 写入 `DeviceType=10`，`AP70X` 写入 `DeviceType=13`。分辨率不能代替型号，旧的 3 档分辨率映射保留为“未指定型号”时的向后兼容默认值。
- **新增 `itp_list_device_models`**：运行时解析本机 `<vendor_dir>/UnifiedDevices/PhysicalDevices/deviceType.xml`（本次安装 57 个型号 / 9 个系列），支持按系列、分辨率、型号子串过滤，并回报每个型号的旋转分辨率、模板注册状态与已标定 `DeviceType`。
- **新增 `itp_register_device_template`**：把 ITP 手工创建的空白工程整目录注册为指定型号模板，校验型号分辨率，从工程元数据读取 `DeviceType` 并写入本地标定索引（`%LOCALAPPDATA%\itpeasy\device_templates\index.json`）。
- **`ProjectSpec` 新增 `device_model` / `device_type` / `is_rotate`**：新建工程可精确选型；`itp_hmiproj_rebuild` 优先使用显式 `device_type`，其次使用已注册模板的标定值，默认以该型号模板作为底座，避免 `1024×768` 被错误改写成 IT7150E。未注册且未给 `device_type` 时返回 `DEVICE_MODEL_NOT_CALIBRATED`。
- **型号元数据回读**：`itp_hmiproj_info` 新增 `device` 块（`device_type` / `screen_size` / `is_rotate` / 同分辨率候选型号）；`itp_hmiproj_export` 导出 `device_type` 与 `is_rotate`。
- **竖屏写入**：`is_rotate=true` 按元数据属性原有 qtype 写回，并允许 `canvas` 使用旋转后的宽高。
- **新建工程名不再沿用底座/模板文件名**：无源重建默认用 `ProjectSpec.project_name` 命名输出 `.hmiproj`，同步写 `ScreenList.Id=-1` 的 `Name`，并重定向复制的 `projectInfo.xml` 的 `projectName` / 清空样例 `projectHint`；`itp_hmiproj_rebuild` 新增 `project_name` 参数可显式覆盖。source 模式仍保留源工程身份。
- MCP 工具总数更新为 **31**；`SKILL.md` 双镜像与 `dsl_schema.md` 已同步型号确认流程。

### 编译产物资源完整性门禁与 runtime.db 占用防护
- **缺陷 A：残缺 `runtime.bin` 不再被判为完整**。`inspect_compile_artifacts`（`runtime/launcher.py`）新增最小只读 qres 名字表解析，要求 `obj/images/` 下每个非空 `.qm`/`.css` 都出现在 `runtime.bin` 名字表中，不比较任何项目专属大小或条目数；新增 `resource_pack_ok`、`runtime_bin_entries`、`resource_missing`、`runtime_bin_parse_error` 字段与 `stage=resource-pack-incomplete`。ITP 在 `runtime.db` 被占用时产出的 257KB/98 条目残缺包不再放行到 `HMISimulator`，`itp_hmiproj_verify` 的 `ok` 也不再是假阳性。
- **缺陷 B：编译/模拟前检测 `runtime.db` 文件锁**。`compile_project_hidden`、`run_simulator_verification` 与 `verify_hmiproj_simulator` 复用文件后端 `ensure_not_locked`（`CreateFileW` 共享冲突探测），在清理/编译/启动模拟器前检查工程根与 `obj/runtime.db`；被占用返回 `error_code=RUNTIME_DB_LOCKED`，消息包含占用路径与「关闭占用进程后重试」建议，禁止静默继续。
- 新增回归测试 `tests/test_runtime_compile_guard.py`（残缺容器、完整容器、不可解析容器、锁场景、verify 入口）；全量回归 **1,377 项**通过（1 项平台 skip）。
- **现场工程整目录副本实测**：`inspect_compile_artifacts` 返回 `complete=True`/`stage=runtime-bundle`（`runtime.bin` 412,432 B，名字表 142 项 = 121 `.sr` + 8 资源 + 10 `.dat` + `runtime.qrc` + `UserScripts.js` + `images` 目录；与容器内 `runtime.qrc` 的 141 条 + `images` 目录交叉一致）；独占持有 `runtime.db` 时 `check_runtime_db_locks` 返回 `RUNTIME_DB_LOCKED`，`compile_project_hidden` 约 4 ms 内 `blocked` 且 `runtime.bin` 哈希/mtime 与 121 个 `.sr` 均未变化。此为门禁证据，不是 ITP 渲染验收。

### 性能优化第一批：资源预检、编译早期中止、导出批量取名与 patch 默认复制资源
- **verify 资源预检快速拒绝**：`itp_hmiproj_verify(auto_compile=true)` 在启动 ITP 前识别「只有 `.hmiproj` 的裸 patch 输出」，同时返回缺失的 `fonts`/`images`/`plugins`/`logo.*` 清单，直接返回 `status="blocked"` 与 `error_code="PROJECT_RESOURCES_MISSING"`，不启动 InoTouchPad。现场副本实测裸目录失败 **95.298s → 0.0005s**（进程内重复调用 0.0003s），并给出 `copy_project_dir=true` 修复提示。对含 `projectInfo.xml`/`images/`/`default_logo.*` 等工程载荷的目录不做误杀——消融实验证明官方示例可缺少 `fonts`/`plugins`/`images` 仍能编译。
- **compile partial-output 阶段早期中止**：隐藏编译在 `partial-output` 阶段连续 20s 无产物变化即快速失败，错误信息包含缺失产物与资源/单实例/保存框排查提示，不再等满 `compile_timeout_s`；每次产物快照变化都会重置计时，慢机器持续生成 `.sr` 不会被误杀。同一裸目录直接 `compile` 实测 **95s 量级 → 26.2s**。
- **export 批量取名**：全工程导出改为一次 `SELECT Id, Name FROM "Screen"` 预载 `Screen.Id → Name`，替换现场工程 3775 次逐控件 `SELECT Name`（全表扫描不使用绑定参数，不受 SQLite 变量上限影响；Group 的 `source_name` 同步走预载表）。现场副本实测 **16.69s → 4.20s**，且 `spec` / `provenance` / `report` 与逐条查询路径完全一致。
- **patch 默认复制工程资源**：`apply_hmiproj_patch`、`app.file_ops.patch_hmiproj` 与 MCP `itp_hmiproj_patch` 的 `copy_project_dir` 默认值改为 `true`，输出目录自动带上 `projectInfo.xml`、`logo.*`、`images/`、`fonts/`、`plugins/`、`history/`（仍跳过 `obj/`、`Backups/`），可直接被 `verify(auto_compile=true)` 编译；显式传 `false` 时仍只发布 `.hmiproj`。verify 的资源预检保留为双保险，源文件只读与 `out_path` 语义不变。
- 新增 12 项定向回归（资源预检不启 ITP、官方示例布局不误杀、partial-output 快速失败且不误杀慢编译、批量取名与逐条结果一致、默认复制/显式关闭复制）；全量 `unittest discover` **1,378 项通过（1 项平台跳过，0 失败，78.1s）**。

### 性能优化第二批：patch/append 减少桥往返、桥 Tier 可观测、ITP 单实例预检与工具耗时日志
- **patch 少一次全库解密**：`apply_hmiproj_patch` 的 `before` 快照移入唯一的写工作副本会话，在 ops 之前采集；仍保留写后明文 `expected` 与发布后加密回读 `after`，审计语义不变，异常路径不发布。单 op 桥请求 4→3、解密 3→2；同机 Tier 0 两轮各 3 次实测单 op 均值 1.361→1.344 / 1.305 s（主要固定收益是省 1 次全库解密 ≈0.13 s/op），30 次链式解密合计 13.34→9.23 / 9.57 s。**注意**：报告预估的 1.11 s 基于“同时省一次快照”，但 before/expected/after 三次全库摘要均为审计所需，实测未达该数值。
- **append 审计批量化**：`NativeSqliteCodec.query_many()` 在单次 native bridge 请求内执行多条只读语句；`_table_snapshot` 将逐表 `PRAGMA`+`SELECT` 合并为每侧 2 个批次（89 表工程每侧约 3 次请求，原约 179 次）。现场工程整目录副本两轮实测：append 1 画面/30 控件 3.925→2.846 / 3.205 s，审计 2.763→1.674 / 1.913 s，bridge 请求 556→208；rebuild 局部 0.462→0.473 s（无退化）。错误映射保持 `continue_on_error=False` 的“失败即抛 `HmiprojCodecError`”，并保留无 `query_many` 的 codec 双实现回退路径。
- **桥传输 Tier 可观测与防降级**：`bridge_cache` 记录最近 Tier 与逐层计数；Tier 1/2/3 首次出现时向 stderr 输出显式降级告警；`itp_doctor` / `itpeasy doctor --json` 通过一次只读 `SELECT 1` 主动探测并输出 `file_backend.bridge_transport`（`last_tier`、`tier_counts`、`degraded`、`probe`）。修复 `cache_dir` 被显式传入时默认禁用 Tier 0 常驻 worker 的隐式行为：现在只有显式 `use_worker=False`（或 `prefer_exe=False`）才关闭 Worker。
- **ITP 单实例预检**：`compile_project_hidden` 在启动 `InoTouchPad.exe` 前调用 `detect_running_itp_processes()`；发现已打开实例时立即返回 `blocked`，`error` 与新增 `itp_open` 字段给出 PID 与 `itp_close_itp`（`save=true, close=true`）关闭建议，绝不结束未授权进程，避免 90~600 s 超时等待。
- **MCP 工具耗时日志**：`tools/call` 每次调用向 stderr 输出一行结构化 JSON `{"event":"mcp_tool_call","tool":...,"duration_ms":...,"ok":...,"bridge_tier":...}`，用于现场把墙钟时间归因到 LLM 回合与具体工具；JSON-RPC 结果结构不变。
- **实测**：现场工程整目录副本（只读原件，所有写入仅发生在 `%TEMP%` 副本）上隐藏编译 `verify(auto_compile=true, force_compile=true, run_simulator=false)` 9.787 s，产物 `complete`、`UserScripts.js` 审计通过，编译后无残留 ITP 进程；本项不构成 HMISimulator 视觉验收。
- 全量回归 **1,375 项**通过（1 项平台 skip；多次实机运行约 80–95 s）；新增回归覆盖 patch 单写会话、批量快照等值、WITHOUT ROWID、Tier 判定/告警、ITP 单实例拒绝与 MCP 耗时日志。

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
