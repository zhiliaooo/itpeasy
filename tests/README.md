# 测试分组与运行方式（v0.7.0）

测试基线运行器是标准库 `unittest`（零第三方依赖）；`pytest` 是可选 `dev` 依赖
（`pip install -e ".[dev]"`）。分组只服务于 pytest：`tests/conftest.py`
在 pytest 收集阶段按**测试文件名**给模块附加 marker，不修改任何
`tests/test_*.py`。unittest 不读取 `conftest.py`，也不会看到这些 marker。

marker 名称在 `pyproject.toml` 的 `[tool.pytest.ini_options].markers` 中声明；
实际分组逻辑在 [`tests/conftest.py`](conftest.py)。

## 四组 + slow

| 标记 | 覆盖范围 |
| --- | --- |
| `dsl` | DSL 模型/校验/schema 契约、语义动作 codec、QDataStream、白盒图表/MQTT、18 驱动/报警/高频控件、版本配置与架构边界：`test_action_codecs`、`test_architecture_boundaries`、`test_backend_capabilities`、`test_backend_routing`、`test_compiler_split`、`test_datastream`、`test_dsl_and_compiler`、`test_dsl_schema_contract`、`test_m4_widgets_and_fidelity`、`test_native_widgets`、`test_roundtrip_v1r7c03spc2`、`test_v05_full_suite`、`test_v06_alarms_and_widgets`、`test_version_management`、`test_whitebox_charts_and_mqtt` |
| `file` | 文件后端 `.hmiproj`：全部 `test_hmiproj_*`（含 `bridge_cache`、`eng_data`、`history_trends`、`i18n_export`、`patch`、`scripts` 等），以及 `test_export_split`、`test_project_split`、`test_rebuild_split` |
| `clipboard` | Qt 剪贴板负载与画面类型：全部 `test_clipboard_*`、`test_compiler_extra_roundtrip`、`test_bridge_screen_kind` |
| `transport` | CLI/REST/MCP、应用层、导入流水线与状态机、隐形编译器/模拟器、打包就绪与验收 harness：`test_bridge_and_mcp`、`test_capability_wiring`、`test_hud_visuals`、`test_import_session`、`test_importer_fidelity`、`test_importers`、`test_importers_workflow_protocol`、`test_launch_itp`、`test_phase1_release_readiness`、`test_phase2_app_and_mcp`、`test_phase3_packaging_and_cli`、`test_runtime_split`、`test_simulator`、`test_transport_boundaries`、`test_tree_split`、`test_unsafe_widgets_guard`（私有仓另含 3 个实机验收模块） |
| `slow` | 与分组标记**叠加**，不互斥。覆盖读写真实 `.hmiproj`、拉起子进程或执行验收 harness 的模块（清单见 `tests/conftest.py` `SLOW_MODULES`） |

未匹配的模块由 `conftest.py` 兜底归入 `transport`。新增 `tests/test_*.py`
时请同步更新 `tests/conftest.py` 中的显式集合，保持分组意图可读。

## 常用命令

```powershell
# 全量基线（v0.6+ 常驻 32 位 Worker 桥，全量 ~1,270 项约 85 秒）
$env:PYTHONPATH = "src"; python -m unittest discover -s tests

# 快速子集：排除 slow（需安装 dev 依赖）
pytest -q -m "not slow"

# 按后端/传输分组
pytest -q -m dsl
pytest -q -m file
pytest -q -m clipboard
pytest -q -m transport
```

如果本地已通过 `pip install -e .` 安装本包，可省略 `$env:PYTHONPATH = "src"`。
注意：公开开源仓已按发布白名单移除 3 个长耗时实机验收测试模块；在无本机 ITP `sqlite3.dll` 的离线/CI 环境中，依赖真实 `.hmiproj` 桥的用例会自动跳过，其余离线单测全绿。
