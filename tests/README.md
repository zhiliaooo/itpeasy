# 测试分组与运行方式

测试基线运行器是标准库 `unittest`；`pytest` 是可选 `dev` 依赖
（`pip install -e ".[dev]"`）。分组只服务于 pytest：`tests/conftest.py`
在 pytest 收集阶段按**测试文件名**给模块附加 marker，不修改任何
`tests/test_*.py`。unittest 不读取 `conftest.py`，也不会看到这些 marker。

marker 名称在 `pyproject.toml` 的 `[tool.pytest.ini_options].markers` 中声明；
实际分组逻辑在 `tests/conftest.py`。

## 四组 + slow

| 标记 | 覆盖范围 |
| --- | --- |
| `dsl` | DSL 模型/校验、语义动作 codec、QDataStream、版本配置与架构边界：`test_action_codecs`、`test_architecture_boundaries`、`test_backend_capabilities`、`test_compiler_split`、`test_datastream`、`test_dsl_and_compiler`、`test_native_widgets`、`test_roundtrip_v1r7c03spc2`、`test_version_management` |
| `file` | 文件后端 `.hmiproj`：全部 `test_hmiproj_*`，以及 `test_export_split`、`test_project_split`、`test_rebuild_split` |
| `clipboard` | Qt 剪贴板负载与画面类型：全部 `test_clipboard_*`、`test_compiler_extra_roundtrip`、`test_bridge_screen_kind` |
| `transport` | CLI/REST/MCP、runtime/importers、验收 harness：`test_bridge_and_mcp`、`test_capability_wiring`、`test_hud_visuals`、`test_importers`、`test_importers_workflow_protocol`、`test_p18_verify_popup_save`、`test_runtime_split`、`test_transport_boundaries`、`test_tree_split`、`test_unsafe_widgets_guard`、`test_widget_pixel_acceptance`、`test_widget_safety_matrix` |
| `slow` | 与分组标记**叠加**，不互斥。当前为构建/检查真实 `.hmiproj`、跑子进程或验收 harness 的长耗时模块：`test_hmiproj_export`、`test_hmiproj_no_source_targets`、`test_hmiproj_project`、`test_hmiproj_rebuild`、`test_hmiproj_screen_fidelity`、`test_hmiproj_script_actions`、`test_hmiproj_serialize`、`test_hmiproj_write_api`、`test_p18_verify_popup_save`、`test_unsafe_widgets_guard` |

未匹配的模块由 `conftest.py` 兜底归入 `transport`。新增 `tests/test_*.py`
时请同步更新 `tests/conftest.py` 中的显式集合，保持分组意图可读。

## 常用命令

```powershell
# 快速子集：排除 slow
pytest -q -m "not slow"

# 按后端/传输分组
pytest -q -m file
pytest -q -m clipboard
pytest -q -m dsl
pytest -q -m transport

# 全量基线（unittest 忽略 pytest marker，仍然会跑 slow 模块）
python -m unittest discover -s tests -v
```

如果本地没有以可编辑模式安装本包，且解释器无法从仓库根导入 `itpeasy`，
在命令前加 `PYTHONPATH=src`（PowerShell：`$env:PYTHONPATH="src"`）。

注意：本仓库没有覆盖率阈值、CI 工作流或 lint/format/type-check 命令；
`slow` 是按模块性质维护的清单，不是计时基准。pytest 未安装时，unittest
路径仍然可用，分组功能静默缺席。