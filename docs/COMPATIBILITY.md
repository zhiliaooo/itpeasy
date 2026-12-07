# ITP 版本兼容矩阵与适配指南

`itpeasy` 将 **工具/DSL 版本** 与 **目标汇川 InoTouchPad (ITP) 软件版本** 解耦管理：

- **DSL Schema 版本**：`1.0`（版本无关中间表示）
- **版本匹配策略（Strict-by-Default）**：
  - `exact`（精确匹配）：直接允许编译与写入。
  - `family_fallback`（同系列小版本回退，如 `V1R7C03*`）：发出告警后允许运行，建议先调用 MCP 工具 `itp_probe_clipboard_version` 确认无属性差异。
  - `unsupported`（未知大版本）：**默认拦截写入**，防止不兼容二进制流导致 ITP 崩溃，除非显式传入 `force_profile`。

## 已记录的 ITP 版本支持矩阵

| ITP 版本 | 状态 | Qt 大版本 | 已验证能力 | 备注 |
| :--- | :---: | :---: | :--- | :--- |
| `V1R7C03SPC2` | `verified` (基线) | Qt 4.8.6 | **剪贴板路径**：15 类手写 DSL + 44 类原生模板编译/重解析；10 类 Golden 覆盖；moc 方法/信号表解码与事件写回；第 1–6 组实机像素校准。<br>**`.hmiproj` 路径**：加密 SQLite 读写（32 位厂商 `sqlite3.dll` 桥）、5 类画面创建/分类、`export-spec`、有源/去源化 `rebuild-spec`、58 类单实例安全矩阵（45 安全 / 13 上下文依赖崩溃）、Phase 18 模板绑定与用户弹窗实机加载验收 | 逐控件与 `.hmiproj` 状态见下表；Qt 布局见 `docs/re/phase-1-qt4-codec.md`；模板类见 `docs/re/phase-6-native-widgets.md`；`.hmiproj` 与安全矩阵见 `docs/re/phase-8-hmiproj-mvp.md` 至 `docs/re/phase-18-template-popup-acceptance.md` |
| `V1R8C01SPC0Beta` | `static_assessed`<br>(`Level B` / **未注册 profile**) | Qt 4.8.6 | 只读拆包 9 模块静态比对：`QtCore4.dll` / `QtGui4.dll` / `sqlite3.dll`（SQLite 3.36.0）SHA256 与基线逐字节一致；V1R8 `sqlite3.dll` 已实测只读打开 `V1R7C03SPC2` 副本；静态元对象 diff（`docs/re/metaobjects_V1R8C01SPC0Beta.json`，789 类，+25/−6 类，+46 属性 / 0 删除） | 尚无实机 V1R8 安装/运行样本；`ProfileRegistry` 严格路由下仍视为 `unsupported`。升级适配前需补实机剪贴板 `dump`/`probe` 与运行态验收，详见 `docs/re/phase-13-v1r8-diff.md`；就绪清单见 [`docs/re/phase-27-v1r8-readiness.md`](docs/re/phase-27-v1r8-readiness.md) |

## `V1R7C03SPC2` 控件能力验证矩阵

验证状态按以下口径记录，不能相互替代：

- **编译/重解析**：由 DSL 编译为剪贴板数据，再解析并重新编码为相同字节；只证明工具链内部一致，不证明 ITP 能接受或正确渲染。
- **Golden**：对真实 ITP 剪贴板样本执行自动化字节级无损往返。`card` 与 `rect` 共用 `RectItem`，此项表示原生类级覆盖，不代表该 DSL 类型的全部属性均已验证。
- **实机证据**：现有文档明确记录的 ITP 渲染、回写或事件机制结论；不代表本次重新执行，也不自动等价于当前编译器生成数据已经完成回写。
- **可解码**：真实剪贴板样本经 `parse_screen_copy` → `build_screen_copy` 逐字节比对通过；只证明字段布局被还原正确，不证明 ITP 接受该数据或渲染正确。
- **模板级（原生模板控件）**：控件没有手写模板，编译时复用真实 ITP 实例捕获的完整属性流（`native_templates.json`）并在原位置替换 `id`/`objectName`/`transform`/几何值，保留 `className` 与两个 `section` 标记的原始位置。证据是「键序、`section` 位置与值、非信封属性流均与捕获一致」；同样不证明渲染，也不覆盖事件/导航之外的运行时行为。事件能力已闭环（2026-11-28）：手写与 native 模板控件均可配 `navigate`/`open_popup` 等事件（写回 `Screen/copy` 头部事件表，`schema <kind>` 可查每类 `methods`/`signal_count`），真机验收 9/9 见 `docs/re/HANDOFF.md` §3。见 `docs/re/phase-6-native-widgets.md`；2026-11-27 已在副本工程实机粘贴 16 个控件（14 原生 + 2 手写）全部渲染。

| DSL 类型 | ITP 原生类 | 编译/重解析 | Golden | 实机证据 | 证据与待补项 |
| :--- | :--- | :---: | :--- | :--- | :--- |
| `text` | `TextField` | 通过 | `single_text`、`styled_card_text`、`whole_screen_copy` | 当前编译器输出已回写（字体/背景/方案 1 内边距圆角） | `2026-11-27-textfield-live-verification.md`、`2026-11-28-widget-calibration-log.md`、`qss_cookbook.md` |
| `card` | `RectItem` | 通过 | `styled_card_text` | 当前编译器输出已回写（像素圆角/无描边/透明底） | `2026-11-28-widget-calibration-log.md`、`qss_cookbook.md` |
| `rect` | `RectItem` | 通过 | `whole_screen_copy`、`styled_card_text` | 当前编译器输出已回写（像素圆角/无描边/透明底） | `2026-11-28-widget-calibration-log.md`、`qss_cookbook.md` |
| `ellipse` | `EllipseItem` | 通过 | **缺失** | 当前编译器输出已回写（填充/无描边/透明环/虚线/状态点） | `2026-11-28-widget-calibration-log.md`、`qss_cookbook.md`；待采集 Golden |
| `line` | `Line` | 通过 | `whole_screen_copy` | 当前编译器输出已回写（水平/垂直/斜线/线宽/虚线/箭头） | `2026-11-28-widget-calibration-log.md`、`qss_cookbook.md` |
| `button` | `Button` | 通过 | `nav_button`、`whole_screen_copy` | 当前编译器输出已回写（字体/QSS/画面跳转） | `2026-11-28-widget-calibration-log.md`、`qss_cookbook.md`、验证记录第 7 节 |
| `bit_button` | `BitButton` | 通过 | `nav_button` | 当前编译器输出已回写（字体/statusData/透明底/切屏） | `2026-11-28-widget-calibration-log.md`、验证记录第 7 节 |
| `word_button` | `WordButton` | 通过 | **缺失** | 未记录 | 待采集 Golden 并回写验证 |
| `number_field` | `NumberIOField` | 通过 | `number_io_field`、`whole_screen_copy` | 当前编译器输出已回写（字体/QSS/方案 1 内边距/变量保留） | `2026-11-28-widget-calibration-log.md`、验证记录第 4 节、`qss_cookbook.md` |
| `string_field` | `StringIOField` | 通过 | **缺失** | 当前编译器输出已回写（字体/QSS/maxLength/方案 1 内边距） | `2026-11-28-widget-calibration-log.md`、`qss_cookbook.md`；待采集 Golden |
| `bit_indicator` | `BitIndicator` | 通过 | `whole_screen_copy`、`screen_with_template` | 未记录 | 待验证当前编译器输出 |
| `word_indicator` | `WordIndicator` | 通过 | **缺失** | 未记录 | 待采集 Golden 并回写验证 |
| `datetime` | `DateTimeField` | 通过 | `whole_screen_copy` | 当前编译器输出已回写（字体/QSSLineEdit/局部日期时间/星期/方案 1 内边距） | `2026-11-28-widget-calibration-log.md`、`qss_cookbook.md` |
| `progress_bar` | `ProgressBarItem` | 通过 | `whole_screen_copy` | 当前编译器输出已回写（字体/QProgressBar::chunk/数值范围/方向/反向/格式/隐藏文字） | `2026-11-28-widget-calibration-log.md`、`qss_cookbook.md` |
| `bar` | `Bar` | 通过 | **缺失** | 未记录 | 待采集 Golden 并回写验证 |

全控件编译/重解析由 `tests/test_dsl_and_compiler.py::TestDslAndCompiler.test_all_supported_widgets_compile_and_reparse` 覆盖；Golden 样本位于 `tests/fixtures/V1R7C03SPC2/`。

另有一批 **44 个原生模板控件**（`Gauge`、`TrendView`、`Table`、`XYCurve`、`Knob`、`LedLightItem`、`PieChart` 等）不在上表：它们没有手写模板，证据等级在剪贴板编码侧统一为「模板级」（清单与限制见 `docs/re/phase-6-native-widgets.md`，覆盖测试为 `tests/test_native_widgets.py`）。结合 Phase 16–17 的干净单实例安全矩阵（`docs/re/phase-17-widget-safety-matrix.md`，测试 `tests/test_widget_safety_matrix.py`）：全目录 **59 个 DSL kind 对应 58 个原生 Qt 类**（`card`/`rect` 共用 `RectItem`），其中 **46 个 DSL kind（45 个原生类）** 在空基准工程副本中打开不崩溃（`safe`，但 **不** 等同于逐类像素级视觉验收），**13 个上下文依赖视图类**（记录于 `src/itpeasy/profiles/V1R7C03SPC2/widgets/unsafe_classes.json`：`AlarmQueryView`、`ArrayTableView`、`DataBaseView`、`DataView`、`EmbedScreenView`、`FileBrowserView`、`GroupDataView`、`IoMonitorView`、`OperationRecordView`、`RecipeView`、`SetIotWiFiIp`、`TagMonitorView`、`UserView`）在缺少对应工程运行上下文时，会在 DB 行写入与剪贴板 `auto_paste` 两条路径上均触发 ITP 崩溃。

### 下一轮补证顺序

1. 为 `ellipse`、`word_button`、`string_field`、`word_indicator`、`bar` 采集脱敏 Golden 样本并加入字节级往返测试；这五类其实已出现在 `dumps/` 的真实整画面样本里（见 `docs/re/phase-2-inventory.md`），可直接作为 Golden 候选做脱敏入库。
2. 将当前编译器生成的数据重新贴入 ITP，逐控件记录画面截图、属性检查、交互行为与撤销结果后，才能把对应项标记为“当前编译器输出已回写”。
3. 对已有 Golden 的控件补充变量绑定、事件、样式和尺寸边界测试，避免把原生类级覆盖误认为全属性覆盖。

## 原生加密工程（`.hmiproj`）直读/直写兼容状态

`src/itpeasy/hmiproj/` 提供与传统 Qt 剪贴板路径（`--mode auto_paste`/`clipboard_only`）**并行增量**的原生加密工程直读直写链路，两条路径共用 `V1R7C03SPC2` profile、Qt 4.8.6 大端属性流编解码与 59 类控件目录。所有 `.hmiproj` 写操作均经 `ensure_write_target_allowed()` 强制限定在副本路径，绝不直接写入源工程或 ITP 安装目录。

### `V1R7C03SPC2`（基线，已验证）

| 能力域 | 状态 | 已验证证据 | 已知边界 / 待补项 |
| :--- | :---: | :--- | :--- |
| 加密 SQLite 读写桥（P8） | 已验证 | 24 B 明文头（`1fbe32e5f7a4a9d0` + 文件字节 + `1000010100402020`）；32 位厂商 `sqlite3.dll`（SQLite 3.36.0）桥在写后保持加密、`PRAGMA integrity_check=ok`，ITP GUI 打开修改后副本正常 | `sqlite3_rekey(db, NULL, 0)` 为空操作，不支持导出明文 `.hmiproj`；仅验证 `V1R7C03SPC2` 密钥与头格式（`docs/re/phase-8-hmiproj-mvp.md`） |
| 工程 / 控件 / 事件写 API（P9–P11） | 已验证 | 4 个厂商样例 222/222 BLOB 逐字节往返；`duplicate-screen`、`copy-widget`、`add-event` 单事务写入；v3（画面复制）与 v4（Button 插入）获 ITP 截图验收 | `duplicate_screen_with_events` 不重映射 `Group.childIds` 与 `Args` 中 `%6` 控件引用（`docs/re/phase-9-hmiproj-project-write.md`、`docs/re/phase-11-write-api.md`） |
| 五类画面分类与统一创建（P12a/P12b/P13） | 已验证 | `ScreenKind` 覆盖 `normal`/`screen_in_screen`/`popup`/`template`/`keyboard`（`FolderId` `-1/0/1/2/3`）；`create_screen`、`bind_template`、`register_popup_preinit`；v6 副本在 ITP 树正常分类计数 | 见下方 Phase 18 交互点开与 `Ctrl+S` 待补项（`docs/re/phase-12a-screen-kinds-probe.md`、`docs/re/phase-13-create-screen-api.md`） |
| DB ↔ DSL 导出与重建（P14–P16） | 结构等价 + 部分实机已验证 | `export-spec`（含 `.provenance.json`）+ `rebuild-spec`（源行复制与 `--no-source --base` 去源化）；v5 与厂商 `demo` 导出→重建→再导出 `compare_specs` 0 差异；59/59 kind 经 `serialize.py` 编译插入与 BLOB 往返通过；v9 `Button` 与 v17 `TrendView` 实机渲染通过 | `screen_in_screen`/`keyboard`/`Group` 壳/画面级事件暂不入 DSL；`rebuild-spec` 暂不回写 `bg_color`/`title_enabled`；`BitButton` 内建切屏导出后重建为 `function` 行（`docs/re/phase-14-db-to-dsl-export.md` 至 `docs/re/phase-16-compiler-db-bridge.md`） |
| 控件安全矩阵（P16–P17） | 已验证 | 58 原生类（59 DSL kind）单类干净实例测试完成：**45 安全原生类（46 安全 DSL kind）** + **13 上下文依赖崩溃类**；13/13 在 DB 行与剪贴板 `auto_paste` 路径均复现崩溃（`docs/re/widget_safety_matrix.json`、`unsafe_classes.json`） | `safe` 仅证明默认空工程副本打开不崩溃，不替代逐类渲染验收；`unsafe_classes.json` 已接入 `V1R7C03SPC2Adapter.load_unsafe_classes()`、`validator.py`（`CONTEXT_DEPENDENT_CRASH_WIDGET` 告警）、`rebuild_from_spec(allow_unsafe_widgets=...)` / `UnsafeWidgetError` 与 `hmiproj rebuild-spec --reject-unsafe-widgets`（`tests/test_unsafe_widgets_guard.py` 15/15；`docs/re/phase-17-widget-safety-matrix.md`） |
| 模板绑定与用户弹窗验收（P18） | 已实机验收 | 修复 `project.py` 中 `register_popup_preinit`/`create_screen` 3 处缺陷；`c1`–`c3` 五副本零崩溃加载，实证缺失 `showTemplate` 时默认显示模板与打开期弹窗升级；并经 `p18_verify_popup_save.py --attach` 完成 `00002:验收弹窗`（`480×300`）交互打开截图与 `Ctrl+S` 保存验证（`PreInitPopupList=40000, 40001, 2` 原样保留，0 崩溃） | 尚未在 `HMISimulator`/`HMIRuntime` 验证构建 `runtime.bin` 后的运行期弹窗预加载，也未在编辑器改动控件脏保存后实测负 ID 墓碑清理（`docs/re/phase-18-template-popup-acceptance.md`） |
| 离线运行时文件同步边界（P10d） | 只读取证完成 | 证实 `runtime.bin`（`qres` 容器）、`runtime.db`（明文 SQLite）、`logo.hex`（RGB565）只在 ITP 构建/导出时成组更新 | 离线直接修改 `.hmiproj` 不会同步更新 `runtime.bin` 等运行时产物，仿真/下载前需由 ITP 打开保存并构建（`docs/re/phase-10d-runtime-resources.md`） |

### `V1R8C01SPC0Beta`（`Level B` 静态与 DLL 兼容，未启用 profile）

- **静态与二进制对比结论（`docs/re/phase-13-v1r8-diff.md`）**：
  - **加密与运行时基底未变**：`sqlite3.dll`（SQLite 3.36.0，32 位）、`QtCore4.dll`、`QtGui4.dll`（Qt 4.8.6）三者 SHA256 与 `V1R7C03SPC2` **逐字节一致**；`InoTouchPad.exe` 中 `.hmiproj` 24 B 头模板（`1fbe32e5f7a4a9d0` + `1000010100402020`）及剪贴板格式串全部保留。
  - **跨版本 DLL 只读互操作实测**：已使用 V1R8 解包出的 `sqlite3.dll` + 基线密钥只读打开 `V1R7C03SPC2` v6 验收副本，`SELECT sqlite_version()` 返回 `3.36.0`，`PRAGMA integrity_check` 返回 `ok`。
  - **Schema 增量（Level B）**：`docs/re/metaobjects_V1R8C01SPC0Beta.json` 覆盖 789 类（对比基线 770 类：+25 新增类、−6 重命名类、+46 声明属性名、**0 属性删除**、0 `revision` 变化）；`ScreenFolder` / `FolderId` / `function` / `PreInitPopupList` / `templateIds` / `childIds` 均未变化；V1R8 新增的 `Users` 表 AES128 密码加密不影响画面读写路径。
- **进入正式支持（从 `static_assessed` 升级）前必须补齐的实机验收项**：
  1. 在真机 `V1R8C01SPC0Beta` 环境中复制基础控件，调用 MCP 工具 `itp_probe_clipboard_version`（或 `itp_inspect_clipboard`），确认剪贴板字节布局与属性流 `section` 顺序；
  2. 用 V1R8 编辑器新建/保存 `.hmiproj` 工程，反向验证基线 `sqlite3.dll` 读取与 `HmiprojProject.list_screens()` / `screen_is_visible()` 分类一致；
  3. 基于上述样本克隆并补充 `src/itpeasy/profiles/V1R8C01SPC0Beta/`（含新增 46 个属性名）及脱敏 Golden 样本后，再从 `unsupported` 放行。

## 升级到新版本 ITP 时的 3 步适配流程

1. 在新版本 ITP 空白画面中复制 1 个基础控件（如静态文本或数值 IO 域），让 AI 调用 MCP 工具 **`itp_probe_clipboard_version`**（或运行 Python 调用 `itpeasy.version.probe.probe_payloads(read_itp_formats())`）获取结构化差异报告。
2. 查看探针输出的分级结果：
   - **Level A（仅版本号变化）**：复制 `src/itpeasy/profiles/V1R7C03SPC2/` 为新版本目录，更新 `manifest.json` 中的 `version_id` 与 `xml_meta.version` 即可。
   - **Level B（控件属性增减）**：按 Diff 清单更新对应 `widgets/*.json` 模板并添加 Golden 测试样本。
   - **Level C（帧结构或 Qt 大版本变化）**：在 `manifest.json` 调整 `qt_major` 并在新目录覆写 `adapter.py`。
3. 将脱敏样本放入 `tests/fixtures/<new_version>/` 并运行 `pytest -v` 确认字节级无损往返通过。

### 用静态属性表区分 Level A / B（可选，但比逐个粘贴快）

粘贴样本只能看到「写入端挑出来写」的键；moc 元对象表在二进制里给出**声明全集**。有新版本安装包时（不必安装），可先用只读副本做一次声明级 diff：

```powershell
# 先把新版本的 6 个模块复制到一个只读目录（不要安装、不要覆盖旧版本）
python tools/recon/metaobject_inventory.py `
    --bin-dir dumps/itp_bin/V1R8C01SPC0Beta `
    --inventory docs/re/inventory_V1R7C03SPC2.json `
    --out docs/re/metaobjects_V1R8C01SPC0Beta.json
python tools/recon/emit_class_properties.py --metaobjects docs/re/metaobjects_V1R8C01SPC0Beta.json --dry-run
```

- 声明属性名集合与 `V1R7C03SPC2` 完全一致 → 倾向 Level A，仍需至少 1 份人工样本确认字节布局；
- 仅新增/删除属性名、枚举值变化 → Level B，更新 `class_properties.json` 起点的 Diff 清单；
- 元对象 `revision` 变化、属性名大面积重排或 Qt 大版本变化 → Level C。

注意：声明表覆盖率为「声明 ⊇ 实际写入」，样本覆盖率仍是 `observed` 那一列（见 `docs/re/phase-5-catalog-schema.md`）。
