# itpeasy 现状（P31-H，2026-12-06）

> 一页式现状说明。架构取舍见 [`ARCHITECTURE.md`](ARCHITECTURE.md)，逆向证据与
> 阶段记录见 [`re/HANDOFF.md`](re/HANDOFF.md)，测试命令见
> [`../tests/README.md`](../tests/README.md)。
>
> 基线：P31-G 完成后的 `master`。P31 计划内的代码迁移与收尾已全部落地。

## 1. 架构边界：一份 DSL，两个后端

**DSL 只有一份；执行后端有两个：文件后端（`.hmiproj`）与剪贴板后端（Qt payload + ITP 桌面）。**

```text
                         JSON DSL
                            │
                    src/itpeasy/dsl/          # 模型、语义校验、动作 codec
                            │
             src/itpeasy/backend/capabilities.py   # 后端能力矩阵 + 检查
                       ╱             ╲
        backend/file/                backend/clipboard/
        .hmiproj 导出/重建            Qt payload / compiler
        （加密 SQLite）               （profiles + qt）
                       ╲             ╱
              runtime/ + bridge/ + cli / server / mcp_server
```

| 层 | 所有权 |
| --- | --- |
| `src/itpeasy/dsl/` | `ScreenSpec`/`ProjectSpec`、语义动作参数、DSL 内一致性校验 |
| `src/itpeasy/backend/capabilities.py` | `FILE_BACKEND`、`CLIPBOARD_BACKEND`、`check_capabilities()`（诊断码而非字符串） |
| `src/itpeasy/backend/file/` | 加密 SQLite 行、导出、重建、逐字节保真；`itpeasy.hmiproj.*` 为兼容 shim |
| `src/itpeasy/backend/clipboard/` | Qt payload、整屏/控件编译、`screenPropertyData`；`itpeasy.dsl.compiler` 为兼容 shim |
| `src/itpeasy/profiles/V1R7C03SPC2/` | 版本常量、控件目录、模板与协议差异 |
| `src/itpeasy/runtime/`、`src/itpeasy/bridge/` | 窗口/焦点/UIPI 检查、剪贴板写入、项目树、粘贴、截图、撤销 |
| `src/itpeasy/cli.py`、`bridge/server.py`、`mcp_server/` | 传输适配器；后端入口经 `backend/facade.py` 或 `backend/capabilities.py` |

两者共享 DSL 模型、语义动作 codec 与能力诊断，但**不共享落盘/粘贴实现**，
也不假装能力相同。

## 2. P31 阶段状态

| 阶段 | 内容 | 状态 |
| --- | --- | --- |
| P31-0 | 边界文档、`backend/protocols.py`、`backend/screen_kinds.py`、import 边界测试 | ✅ 已完成 |
| P31-A | 语义动作 codec 注册表，导出/重建/编译/校验统一委托 | ✅ 已完成 |
| P31-B | 桌面编排从 `bridge` 拆到 `runtime/`，旧路径保留 shim | ✅ 已完成 |
| P31-C | 导入工作流阶段拆分 + `ApplyController` / `ControllerFactory` 协议 | ✅ 已完成 |
| P31-D | 文件后端迁入 `backend/file/`，`hmiproj` 变兼容 shim | ✅ 已完成 |
| P31-E | 剪贴板编译器迁入 `backend/clipboard/`，`dsl.compiler` 变 shim | ✅ 已完成 |
| P31-F | CLI/bridge/MCP 经 `backend/facade.py` 取后端入口，transport 边界测试 | ✅ 已完成 |
| P31-G | compiler / export / rebuild / runtime-tree / file-project 巨型模块拆分为包/阶段模块 | ✅ 已完成 |
| P31-H | 测试分组 marker、`tests/README.md`、本现状页 | ✅ 已完成 |

**P30-1 收尾**：`check_capabilities` 已接入 CLI `--backend`、REST `backend`
字段与 MCP validate 工具；默认输出不变，仅在显式请求时追加
`backend` / `capability_issues`。

## 3. 后端能力差异摘要

权威来源：[`src/itpeasy/backend/capabilities.py`](../src/itpeasy/backend/capabilities.py)。
`BackendCapabilities` 只回答“这个后端能否做到”，具体 Qt type flag / folder id
仍留在各自协议模块，并由一致性测试锁定。

| 能力 | 文件后端 | 剪贴板后端 |
| --- | --- | --- |
| 离线执行 | ✅ | ❌ 需要 ITP 桌面会话 |
| 五类画面（normal/template/popup/screen_in_screen/keyboard） | ✅ | ✅ |
| 空 `screen_in_screen` / `keyboard` | ✅ | ✅ |
| Group 行 | ✅ 完整 | ⚠️ 仅新画面一次性 whole-screen；已有画面追加不支持 |
| 更新已有画面 | ✅ rebuild/patch | ❌ 无通用 in-place patch |
| screen id | 可分配/保留 | 只能预测，粘贴时由 ITP 分配 |
| `%2` / `%6` 引用重映射 | ✅ | ⚠️ 仅 raw native 保守路径 |
| `%1` / `%3` / `%7` / `%10` 重映射 | ❌ | ❌ |
| 验收表面 | DB 回读 / 字节往返 | 编辑器粘贴、截图、模拟器 |

结构化差异由 `check_capabilities()` 返回 `CapabilityIssue`（`error` /
`warning` / `info`）；调用方应把“后端限制”和“DSL 非法”分开呈现。

## 4. 测试分组与命令

分组只属于 pytest，不要求安装 pytest；unittest 仍是基线运行器。

| 标记 | 范围 |
| --- | --- |
| `dsl` | DSL、动作 codec、datastream、版本配置、架构边界 |
| `file` | `.hmiproj` 文件后端及 export/rebuild 拆分守护 |
| `clipboard` | Qt 剪贴板负载与画面类型 |
| `transport` | CLI/bridge/MCP、runtime/importers、验收 harness；未匹配模块的兜底组 |
| `slow` | 叠加标记：真实 `.hmiproj` 构建/检查、子进程与验收 harness 模块 |

```powershell
pytest -q -m "not slow"        # 快速子集
pytest -q -m file              # 或 clipboard / dsl / transport
pytest -q -m slow              # 单独跑长耗时模块
python -m unittest discover -s tests -v   # 全量；unittest 忽略 pytest marker
```

`tests/conftest.py` 在收集阶段按文件名补 marker；marker 声明在
`pyproject.toml`。详细清单见 [`../tests/README.md`](../tests/README.md)。

## 5. 诚实的遗留边界

- **V1R8 仅 Level B**：V1R8 profile 只有静态 diff（Qt 4.8.6、`sqlite3.dll`、
  加密头/核心表一致），没有 V1R8 实机桌面与真实样本验收；不能宣称完整支持。
- **`report_view` 编辑器不绘制**：注入工程级 `ReportList.StreamData` /
  `ReportCell` / `Tags` 后编辑器仍不显示，必须用厂商 HMISimulator 或人工验收。
- **引用重映射缺口**：`EmbedScreenView.screenId` 与 `KeyboardScreenId` 的
  screen-id 重映射未实现（两个后端一致）。
- **原始文本边界**：`%1` / `%3` / `%7` / `%10` 参数原样保留，不做语义重映射；
  `PrintBitMap` 的 7 个未设置参数继续保持 native。
- **剪贴板后端局限**：无已有画面通用 patch；Group 只能随新画面一次性粘贴；
  粘贴失败可能已写剪贴板，只能带原因降级为 `clipboard_only`。
- **验收边界**：编译/重新解析成功与逐字节金样不等于 ITP 渲染验收；桌面功能
  变更后仍需截图检查裁切、重叠与位置。
- **工程性声明**：本仓库没有覆盖率阈值、CI 工作流、lint/format/type-check
  命令；不要引用不存在的门槛。`slow` 列表按模块性质维护，不是耗时基准。