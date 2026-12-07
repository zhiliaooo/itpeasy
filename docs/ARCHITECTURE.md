# itpeasy 架构边界（P31 迁移记录）

> 状态：**P30-0～P30-2、P31-0～P31-H 已全部落地**。基线以当前 `master` 为准。
> DSL 只有一份；文件后端与剪贴板后端各自拥有实现；transports 经
> `backend/facade.py` 或 `backend/capabilities.py` 访问后端契约。
>
> 相关文档：[`COMPATIBILITY.md`](COMPATIBILITY.md)、[`STATUS.md`](STATUS.md)、
> [`docs/re/HANDOFF.md`](re/HANDOFF.md)、
> [`docs/re/phase-27-v1r8-readiness.md`](re/phase-27-v1r8-readiness.md)。

## 0. 一句话

**DSL 只有一份；执行后端有两个：文件后端（`.hmiproj`）与剪贴板后端（Qt payload + ITP 桌面）。**
两者共享语义模型与动作解析，但不共享“如何落盘/如何粘贴”的代码，也不假装能力相同。

当前最大的结构问题不是模块太大，而是**这两条路径的能力差异散落在 `validator`、`compiler`、
`adapter`、`tree`、`export`、`rebuild`、`automation` 里**，每加一个能力要改很多处，且容易把
“后端限制”误写成“DSL 非法”。

## 1. 两条路径的契约

| 维度 | 文件后端（`hmiproj`） | 剪贴板后端（Qt + bridge） |
| --- | --- | --- |
| 输入 | `ProjectSpec` + provenance | `ProjectSpec` / `ScreenSpec` |
| 输出 | 加密 SQLite 行、`runtime.*` 可后续构建 | 4 种核心剪贴板格式 |
| 运行条件 | 离线，不需要 ITP | 需要 ITP 窗口、焦点、UIAccess |
| 时间语义 | 确定性，可重复 | 受 UI 状态、模态框、剪贴板归属影响 |
| ID | 可分配、可保留、可预测 | ITP 粘贴时分配；只能事后回读/事前预测 |
| 已有画面 | 可清空重建，也可按行/属性 patch | 主要是新建/粘贴；没有通用 in-place patch |
| 未知字段 | source 模式逐字节保留 | 只能保留已解析的 QVariant/raw 字段 |
| 失败方式 | 抛异常 / 结构化 issue，工程副本可丢弃 | 可能成功写剪贴板但粘贴失败，需保留降级原因 |
| 验收 | 字节往返、`integrity_check`、DB 回读 | ITP 粘贴、截图、属性面板、模拟器 |

**不要**把两条路径的“能力上限”合并成一个布尔值。正确表达是每个后端一份
`BackendCapabilities`，由 CLI/REST/MCP 在计划阶段检查并给出 warning/error。

## 2. 能力矩阵（P30-0 草案）

> 图例：✅ 完整；⚠️ 有条件；❌ 不支持；— 不适用。

| 能力 | 文件后端 | 剪贴板后端 | 说明 |
| --- | --- | --- | --- |
| `normal` 画面 | ✅ | ✅ | 两边都支持整屏创建 |
| `template` 画面 | ✅ | ✅ | 模板 id 为负；剪贴板可粘贴 |
| `popup` 画面 | ✅ | ✅ | 剪贴板 title 需 `screenPropertyData.title` + `screenI18n` |
| `screen_in_screen` | ✅ | ⚠️ | 剪贴板只能空壳/整屏；`EmbedScreenView.screenId` 不重映射 |
| `keyboard` | ✅ | ⚠️ | 剪贴板只验证空壳；`KeyboardScreenId` 不重映射 |
| 空 `keyboard` / 空 `screen_in_screen` | ✅ | ✅ | DSL 允许；normal 仍禁止空画面 |
| Group 行 | ✅ | ⚠️ | 剪贴板只支持 whole-screen；新画面 one-shot；已有画面追加不支持 |
| 已有画面更新 | ✅ | ❌ | 文件可 rebuild/patch；剪贴板没有通用 patch |
| 精确分配 screen id | ✅ | ❌ | 剪贴板只能预测；`screenI18n.refId` 必须等于实际 id |
| `%2` 画面引用重映射 | ✅ | ⚠️ | 剪贴板只对 raw native 保守重映射 |
| `%6` 控件引用重映射 | ✅ | ⚠️ | 文件用 `widget_id_map`；剪贴板同 raw native 路径 |
| `%1/%3/%7/%10` 重映射 | ❌ | ❌ | 共同边界：原样保留；`%7`/`%10` 可加 warning |
| `EmbedScreenView.screenId` 重映射 | ❌ | ❌ | 已知缺口；两边都未实现 |
| `KeyboardScreenId` 重映射 | ❌ | ❌ | 已知缺口；两边都未实现 |
| `PrintBitMap` | ⚠️ | ⚠️ | 保持 native；7 个 `<No value>` 无语义 |
| `report_view` 渲染验收 | — | ⚠️ | 编辑器不绘制；只能 HMISimulator/人工 |
| 源工程逐字节保留 | ✅ | — | 文件 source 模式；剪贴板无“源行”概念 |
| 离线运行 | ✅ | ❌ | 剪贴板必须桌面 |
| 可回滚/可丢弃副本 | ✅ | ⚠️ | 文件写副本；剪贴板依赖 ITP undo |

### 2.1 当前实现与矩阵的偏差（需要在 P30-1 收敛）

| 知识 | 当前位置 | 问题 |
| --- | --- | --- |
| 五类画面 kind | `src/itpeasy/dsl/validator.py:80` | 把后端能力写成了 DSL 常量 |
| 五类 type flag | `src/itpeasy/profiles/V1R7C03SPC2/adapter.py:66` | 剪贴板协议常量，却与 validator 各存一份 |
| 五类 folder id | `src/itpeasy/hmiproj/project.py` `KIND_TO_FOLDER_ID` | 文件协议常量，第三份 |
| 树节点/菜单键 | `src/itpeasy/bridge/tree.py` | 第四份；只属于剪贴板桌面 |
| 导出/重建集合 | `src/itpeasy/hmiproj/export.py`、`rebuild.py` | 第五、六份 tuple |
| 空画面规则 | `src/itpeasy/dsl/validator.py` | 实际上是“每 kind 能力”，不是通用语义 |
| Group apply 限制 | `src/itpeasy/bridge/automation.py` | 硬编码 warning；应来自 capability |
| 语义动作分支 | `models.py` / `validator.py` / `export.py` / `rebuild.py` / `compiler.py` | 每加一个动作改 5 处 |

## 3. 目标分层

```text
                    JSON DSL
                       │
              dsl/models.py              # 纯意图：屏幕/控件/事件/Group
                       │
              dsl/validator.py           # 只校验 DSL 自身一致性
                       │
          backend/capabilities.py        # 后端能力矩阵 + 检查
                    ╱         ╲
     backend/file/              backend/clipboard/
     export/ rebuild/ project/  compiler/ (Qt payload)
     .hmiproj (加密 SQLite)      profiles + qt
                    ╲         ╱
        runtime/ (桌面)  +  transports (cli / bridge / mcp_server)
```

### 3.1 所有权

| 层 | 拥有 | 不拥有 |
| --- | --- | --- |
| `dsl/` | `ScreenSpec`/`ProjectSpec`/`WidgetSpec`/`GroupSpec`、语义动作参数、通用校验 | Qt 编码、SQLite、窗口、剪贴板 |
| `backend/capabilities.py` | `ScreenKind`、`BackendCapabilities`、能力检查 | 具体 payload/SQL |
| `profiles/<version>/` | 版本常量、目录、模板、协议差异 | 业务流程、树 OCR 状态机 |
| `backend/file/`（实现；`hmiproj/` 仅兼容 shim） | 导出、重建、工程行模型、加密 SQLite | 剪贴板、bridge |
| `backend/clipboard/`（实现；`dsl/compiler.py` 仅兼容 shim） | Qt payload、整屏/控件编译、screenPropertyData | SQLite 行、项目树点击 |
| `runtime/` | 桌面窗口、焦点/UIPI、项目树 OCR、粘贴、截图、撤销 | DSL 语义、文件行、HTTP/MCP 协议 |
| `bridge/`、`mcp_server/`、`cli.py` | CLI/REST/MCP 参数、序列化、错误映射；后端入口经 facade/能力契约 | 核心编译/写库/粘贴实现 |
| `transports/` | CLI/REST/MCP 参数与序列化 | 核心编译/写库 |

### 3.2 共享与分离

**共享：**

- DSL 模型与 JSON 形状；
- 语义动作的 `parse_raw -> Params` 与 `Params -> raw_args`（动作 codec）；
- 诊断码/严重级别；
- 版本 manifest 中的协议能力声明。

**分离：**

- 文件：SQL 行、FolderId、source-preserve、screen id 分配；
- 剪贴板：framing、QVariant、screenPropertyData、ScreenTree/copy、ID 预测；
- 项目树：OCR 标签、右键菜单、粘贴动作；
- 验收：字节往返 vs 截图/模拟器。

## 4. `BackendCapabilities` 草案

```python
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class GroupSupport(StrEnum):
    FULL = "full"                 # 任意画面可建/追加
    NEW_SCREEN_ONLY = "new_screen"  # 仅新画面 one-shot
    WHOLE_SCREEN_ONLY = "whole_screen"
    NONE = "none"


class IdMode(StrEnum):
    ASSIGNED = "assigned"   # 后端可分配/保留
    PREDICTED = "predicted" # UI 分配，事前只能预测


@dataclass(frozen=True)
class BackendCapabilities:
    name: str
    offline: bool
    screen_kinds: frozenset[str]
    empty_screen_kinds: frozenset[str]
    group_support: GroupSupport
    update_existing_screen: bool
    id_mode: IdMode
    remapped_refs: frozenset[str]
    render_surfaces: frozenset[str]  # {"editor", "simulator", "db"}
```

建议能力检查返回结构化诊断，而不是字符串：

```python
@dataclass(frozen=True)
class CapabilityIssue:
    code: str          # e.g. GROUP_NOT_SUPPORTED
    severity: str      # error | warning | info
    message: str
    context: dict
```

```python
def check_capabilities(spec: ProjectSpec, caps: BackendCapabilities) -> list[CapabilityIssue]:
    ...
```

### 4.1 两个后端的初始值

```python
FILE_BACKEND = BackendCapabilities(
    name="file",
    offline=True,
    screen_kinds=frozenset({"normal", "template", "popup", "screen_in_screen", "keyboard"}),
    empty_screen_kinds=frozenset({"screen_in_screen", "keyboard"}),
    group_support=GroupSupport.FULL,
    update_existing_screen=True,
    id_mode=IdMode.ASSIGNED,
    remapped_refs=frozenset({"%2", "%6"}),
    render_surfaces=frozenset({"db"}),
)

CLIPBOARD_BACKEND = BackendCapabilities(
    name="clipboard",
    offline=False,
    screen_kinds=frozenset({"normal", "template", "popup", "screen_in_screen", "keyboard"}),
    empty_screen_kinds=frozenset({"screen_in_screen", "keyboard"}),
    group_support=GroupSupport.NEW_SCREEN_ONLY,
    update_existing_screen=False,
    id_mode=IdMode.PREDICTED,
    remapped_refs=frozenset({"%2", "%6"}),
    render_surfaces=frozenset({"editor", "simulator"}),
)
```

> 注：`report_view` 虽然在 `editor` 可粘贴，但只有 `simulator` 能证明渲染；这属于
> `render_surfaces` 之外的 `verification` 属性，P30-1 再细化。

## 5. 迁移顺序

| 阶段 | 动作 | 退出标准 |
| --- | --- | --- |
| **P30-0（本文）** | 定义边界、能力矩阵、所有权 | 本文评审通过；不改代码 |
| **P30-1** | 新增 `dsl/kinds.py` + `backend/capabilities.py`；把 validator 的 kind 常量、adapter 的 type flag、project 的 folder id 收敛为能力表读取；`check_capabilities` 只加 warning，不改现有输出 | 五类 kind 的单测通过；当前行为不变 |
| **P30-2** | 新增动作 codec 注册表；先迁一个动作族（如 tag-ref），再迁全部；export/rebuild/compiler/validator 共用 | 新增动作只改一个 codec；raw 字节往返不变 |
| **P30-3** | 按后端拆 `compiler`/`export`/`rebuild`/`automation`/`tree`；保留旧 import 别名 | 行为零变化；定向测试全绿 |
| **P30-4** | 测试分 `dsl/file/clipboard/transport`；slow marker；`STATUS.md`；清理 dumps/旧 worktree | 快速子集 <2 分钟；现状文档一页读完 |

### 5.1 P30-1 的最小切片

1. `dsl/kinds.py`：

```python
class ScreenKind(StrEnum):
    NORMAL = "normal"
    TEMPLATE = "template"
    POPUP = "popup"
    SCREEN_IN_SCREEN = "screen_in_screen"
    KEYBOARD = "keyboard"
```

2. `backend/capabilities.py`：上面的 dataclass + `FILE_BACKEND`/`CLIPBOARD_BACKEND`。
3. `validator.py`：`VALID_SCREEN_KINDS` 改为 `frozenset(k.value for k in ScreenKind)`，空画面规则改为
   `kind not in caps.empty_screen_kinds` 的语义检查；**先不删除旧常量**，保留别名。
4. `adapter.py` / `project.py`：`SCREEN_TYPE_FLAGS`/`KIND_TO_FOLDER_ID` 保留为协议映射，
   但新增测试断言它们覆盖 `ScreenKind` 全集。
5. `bridge/tree.py`：保留 OCR keys，但新增“每个 kind 都有 folder/add/items 键”的一致性测试。

这一步不改任何输出，只把“有几份 kind 表”变成“有测试保证的几份协议表”。

## 6. 非目标

- 不重写 Qt `QDataStream`/加密 SQLite；这些已有逐字节证据。
- 不改变 DSL JSON 字段名与语义。
- 不删除 phase 文档；它们保留为证据库。
- 不把文件路线改成“先写剪贴板再转 SQL”，也不把剪贴板路线改成“先建工程再导出”。
- 不为了统一而让文件后端 import `bridge`。

## 7. 待定决策

1. `hmiproj` 是否物理改成 `backend/file/`，还是保留名字、只在文档中定义所有权？
   - 建议：**先保留名字**，P30-3 再决定；迁移 import 的收益低于风险。
2. `dsl/compiler.py` 是否改名 `backend/clipboard/compiler.py`？
   - 建议：**P30-1 先加 docstring/别名**，P30-3 再移动，避免外部脚本断。
3. profile adapter 是否拆成 `ClipboardProfile`/`FileProfile`？
   - 建议：先不拆；版本差异目前主要是常量与 payload，文件差异在 `hmiproj` 内。
4. `screen_animation`/`i18n_fonts_hex` 是否改成语义字段？
   - 建议：P30-2 再做，先保留字段名，加 `protocol` 前缀的文档说明。
5. `report_view` 是否需要模拟器验收通道？
   - 建议：暂不做；记录为人工/模拟器验收边界，等有真实需求。

## 8. P30-0 验收

- 本文与 `docs/re/HANDOFF.md`、`COMPATIBILITY.md` 无事实冲突；
- 能力矩阵覆盖当前五类画面、Group、引用重映射、report_view；
- 明确“DSL 一份、后端两份”的边界；
- 不修改 `src/**`、`tests/**`、`tools/**`。

## 9. 实施状态

- **P30-0**：本文完成。
- **P30-1（已提交）**：已新增 `src/itpeasy/dsl/kinds.py`（`ScreenKind`、
  `SPEC_SCREEN_KINDS`、`EMPTY_SCREEN_KINDS`、兼容别名 `VALID_SCREEN_KINDS`）与
  `src/itpeasy/backend/capabilities.py`（`BackendCapabilities`、`GroupSupport`、
  `IdMode`、`CapabilityIssue`、`check_capabilities`、两个初始后端）；
  `hmiproj.models.ScreenKind` 改为从 DSL 复用；validator 的空画面规则改读
  `EMPTY_SCREEN_KINDS`。新增 `tests/test_backend_capabilities.py`，并断言
  Qt type flag / SQLite folder id 映射覆盖 `SPEC_SCREEN_KINDS`。
- **P30-2（已提交）**：新增 `src/itpeasy/dsl/actions.py` 的
  `ActionCodec`/`ActionParamIssue`/注册表，先迁 `set_value`、`get_user_name`、
  `get_password`、`invert_bit` 四个单一 tag-ref 动作；`models.py` 的
  `SEMANTIC_ACTION_TYPES`/`SLOTS` 从注册表合并，`export`/`rebuild`/`compiler`/
  `validator` 四个调用点统一查 codec。原始 `slot`/`args`/`signal` 仍优先保留，
  codec 只在 authored 无 raw args 时组装。新增 `tests/test_action_codecs.py`。
- **P31-0（`923789a`）**：新增 `backend/protocols.py`、`backend/screen_kinds.py`
  与 import 边界测试；五类画面的 FolderId/type flag/空画面规则收敛为一张表。
- **P31-A（`b436a96`）**：30 个语义动作 codec 注册表；`export`/`rebuild`/
  `compiler`/`validator` 不再各自维护 `slot == ...` 分支，raw 字节往返不变。
- **P31-B（`172d65c`）**：桌面编排拆到 `runtime/`（controller / screen /
  project / capture_undo / tree / window / capture）；`bridge/automation.py`
  等旧路径改为 shim，`BridgeController` 公共签名与串行锁不变。
- **P31-C（`c0e9835`）**：`importers/workflow.py` 拆为 7 个显式阶段，
  `ApplyController`/`ControllerFactory` 协议注入，`WorkflowResult` 与默认
  “校验后停止”行为不变。
- **P31-D（`a402235`）** / **P31-E（`bbee1f7`）**：文件后端迁入
  `backend/file/`、剪贴板编译器迁入 `backend/clipboard/`；`hmiproj` 与
  `dsl.compiler` 保留兼容 shim，`dsl/__init__` 不再 eager import compiler。
- **P31-F（`10980c4`）**：新增 `backend/facade.py`；CLI 不再直接 import
  `itpeasy.hmiproj` / `itpeasy.dsl.compiler`，bridge/MCP 保持干净；
  `tests/test_transport_boundaries.py` 锁定边界。
- **P31-G（已完成）**：`rebuild` 按阶段拆为 14 个 `rebuild_parts` 模块
  （`7934b92`）、`export` 拆为 reader/projector（`6cccbad`）、`compiler`
  拆为 8 个模块（`d8a285d`）、`runtime/tree` 拆为 OCR/input/inspect/
  operations（`87f6513`）、`backend/file/project` 拆为 model/writes/batch
  （`207b9e4`）。范围内模块均 < 800 行，旧路径与 monkeypatch 兼容有专项测试。
- **P30-1 收尾（`de57e41`）**：`check_capabilities` 接入 CLI
  `--backend`、REST `backend` 字段与 MCP validate 工具；默认输出不变，
  新增 `backend` / `capability_issues` 仅在显式请求时出现。
- **P31-H（`f93203a`）**：`pyproject.toml` 五组 pytest marker、
  `tests/conftest.py` 按文件名附加分组、`tests/README.md`、`docs/STATUS.md`；
  unittest 仍是基线运行器，不要求安装 pytest。
- **计划内剩余**：无。本次范围外的大文件
  （`cli.py`、`bridge/hud.py`、`dsl/actions.py`、`dsl/validator.py`、
  `importers/mapper.py`、`importers/sources/vector_tree.py`）不属 P31-G
  声明的巨型模块清单，未在本次迁移中拆分。

## 10. P31 实施记录：协议表、import 边界与模块拆分

- 新增 `src/itpeasy/backend/screen_kinds.py`：`ScreenKindSpec` 把五类画面的
  `ScreenList.FolderId`、`ScreenTree/copy` type flag、是否允许空画面收敛为一张表；
  `KIND_TO_FOLDER_ID`/`FOLDER_ID_TO_KIND`/`SCREEN_TYPE_FLAGS` 从该表派生。
- `src/itpeasy/profiles/V1R7C03SPC2/adapter.py` 与
  `src/itpeasy/backend/file/project.py` 改为引用该表；历史名字保留。
- 新增 `src/itpeasy/backend/protocols.py`：`ProjectReadBackend`、
  `ProjectWriteBackend`、`ClipboardCompiler`、`DesktopRuntime`、`Transport`。
- 新增 `tests/test_architecture_boundaries.py`：AST 扫描 import 边界；
  `dsl.compiler`/`dsl.validator` 对 `profiles`/`qt` 的耦合最初是显式过渡白名单，
  P31-E 搬迁后在 `745c594` 收紧为“只有 `backend.clipboard` 可依赖 profiles/qt，
  `backend.file` 仅允许 `qt.datastream`”。
- 兼容 shim 规则已落实：P31-D/P31-E 搬迁后旧 import 路径继续可用；
  新代码不得新增对旧路径的依赖；P31-F 起 transports 经
  `backend/facade.py` 或 `backend.capabilities.py` 访问后端契约。
- P31-G 的模块拆分为机械搬移，旧路径 shim 与 monkeypatch 点保留：
  `rebuild.py` 仍是模块并持有 `NativeSqliteCodec`/`is_encrypted` 的 patch 敏感
  调用；`runtime/tree.py` 仍是模块并持有 `inspect_project_tree` 与
  `_ocr_pil_image`；export/compiler/project 的包根 re-export 全部历史名称。