"""Device catalog, explicit model selection, and template registry tests."""

from __future__ import annotations

import json
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from itpeasy.app.device_models import (
    list_device_models,
    validate_project_device,
)
from itpeasy.app.device_templates import (
    get_device_templates_dir,
    list_device_templates,
    register_device_template,
    remove_device_template,
    resolve_device_template,
)
from itpeasy.backend.file.device_catalog import (
    DeviceCatalog,
    DeviceModel,
    load_device_catalog,
)
from itpeasy.backend.file.rebuild_parts.device import _apply_project_device, _apply_project_name
from itpeasy.backend.file.rebuild_parts.io import _prepare_out_dir
from itpeasy.dsl.models import ProjectSpec
from itpeasy.mcp_server.server import MCPDispatcher
from itpeasy.backend.file.project import (
    QT_TYPE_BOOL,
    QT_TYPE_INT,
    QT_TYPE_QSTRING,
    QT_TYPE_QSIZE,
    encode_property_stream,
)
from itpeasy.qt.datastream import WidgetProperty

_SAMPLE_XML = """<?xml version="1.0" encoding="utf-8"?>
<context>
<IT7000>
<Info>
\t<DeviceTypeName>IT7150E</DeviceTypeName>
\t<ScreenSize>1024x768</ScreenSize>
</Info>
<Info>
\t<DeviceTypeName>AP70X</DeviceTypeName>
\t<ScreenSize>1024x768</ScreenSize>
</Info>
</IT7000>
<ITU7000>
<Info>
\t<DeviceTypeName>ITU7070E</DeviceTypeName>
\t<ScreenSize>800x480</ScreenSize>
</Info>
</ITU7000>
</context>
"""


class _FakeCodec:
    def __init__(self, blob: bytes) -> None:
        self.blob = blob
        self.queries: list[str] = []

    def query(self, path: Path, sql: str) -> list[tuple[str, str]]:
        self.queries.append(sql)
        return [("0", self.blob.hex())]


class _RecordingWriter:
    def __init__(self) -> None:
        self.calls: list[tuple[int, str, object, int]] = []

    def set_screen_property(self, screen_id: int, key: str, value: object, qtype: int = 0) -> None:
        self.calls.append((screen_id, key, value, qtype))


def _metadata_blob(
    *,
    device_type: int = 10,
    is_rotate: bool = False,
    screen_size: tuple[int, int] = (1024, 768),
) -> bytes:
    return encode_property_stream(
        [
            WidgetProperty("Version", QT_TYPE_INT, 0, 1),
            WidgetProperty("DeviceType", QT_TYPE_INT, 0, device_type),
            WidgetProperty("IsRotate", QT_TYPE_BOOL, 0, is_rotate),
            WidgetProperty("ScreenSize", QT_TYPE_QSIZE, 0, screen_size),
            WidgetProperty("Name", QT_TYPE_QSTRING, 0, "base_project"),
        ],
        qt_major=4,
    )


class TestDeviceCatalog(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.xml_path = Path(self.tmp.name) / "deviceType.xml"
        self.xml_path.write_text(_SAMPLE_XML, encoding="utf-8")
        self.catalog = load_device_catalog(self.xml_path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_parses_models_series_and_resolutions(self) -> None:
        self.assertTrue(self.catalog.available)
        self.assertEqual(len(self.catalog.models), 3)
        self.assertEqual(self.catalog.series, ["IT7000", "ITU7000"])
        self.assertEqual(self.catalog.find("IT7150E").resolution, "1024x768")
        self.assertEqual(self.catalog.find("it7150e").name, "IT7150E")
        self.assertIsNone(self.catalog.find("Missing"))

    def test_matches_landscape_and_rotated_resolution(self) -> None:
        landscape = self.catalog.candidates_for(1024, 768)
        self.assertEqual([m.name for m in landscape], ["IT7150E", "AP70X"])
        portrait = self.catalog.candidates_for(768, 1024, is_rotate=True)
        self.assertEqual([m.name for m in portrait], ["IT7150E", "AP70X"])
        self.assertEqual(self.catalog.candidates_for(800, 480)[0].name, "ITU7070E")

    def test_filter_by_series_resolution_and_query(self) -> None:
        self.assertEqual(
            [m.name for m in self.catalog.filter(series="IT7000", resolution="1024x768")],
            ["IT7150E", "AP70X"],
        )
        self.assertEqual([m.name for m in self.catalog.filter(query="70x")], ["AP70X"])
        self.assertEqual([m.name for m in self.catalog.filter(resolution="480x800")], ["ITU7070E"])

    def test_list_device_models_reports_registered_templates(self) -> None:
        with tempfile.TemporaryDirectory() as data_dir, patch.dict(
            os.environ, {"ITP_DATA_DIR": data_dir}
        ):
            result = list_device_models(catalog=self.catalog, resolution="1024x768")
            self.assertTrue(result["ok"])
            self.assertEqual(result["count"], 2)
            self.assertFalse(any(m["registered_template"] for m in result["models"]))
            self.assertEqual(result["registered_template_count"], 0)


class TestProjectSpecDeviceFields(unittest.TestCase):
    def test_from_dict_accepts_explicit_device_selection(self) -> None:
        spec = ProjectSpec.from_dict(
            {
                "screens": [
                    {
                        "screen_name": "main",
                        "canvas": {"width": 1024, "height": 768},
                        "widgets": [
                            {"type": "text", "name": "t", "x": 0, "y": 0, "width": 10, "height": 10}
                        ],
                    }
                ],
                "canvas": {"width": 1024, "height": 768},
                "device_model": " AP70X ",
                "device_type": 13,
                "is_rotate": False,
            }
        )
        self.assertEqual(spec.device_model, "AP70X")
        self.assertEqual(spec.device_type, 13)
        self.assertIs(spec.is_rotate, False)
        payload = spec.to_dict()
        self.assertEqual(payload["device_model"], "AP70X")
        self.assertEqual(payload["device_type"], 13)

    def test_rejects_non_integer_device_type_and_non_boolean_rotation(self) -> None:
        base = {
            "screens": [
                {
                    "screen_name": "main",
                    "canvas": {"width": 1024, "height": 768},
                    "widgets": [
                        {"type": "text", "name": "t", "x": 0, "y": 0, "width": 10, "height": 10}
                    ],
                }
            ]
        }
        with self.assertRaises(ValueError):
            ProjectSpec.from_dict({**base, "device_type": "13"})
        with self.assertRaises(ValueError):
            ProjectSpec.from_dict({**base, "device_type": True})
        with self.assertRaises(ValueError):
            ProjectSpec.from_dict({**base, "is_rotate": 1})


class TestDeviceValidation(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = DeviceCatalog(
            models=[
                DeviceModel("IT7150E", "IT7000", 1024, 768),
                DeviceModel("AP70X", "IT7000", 1024, 768),
                DeviceModel("ITU7070E", "ITU7000", 800, 480),
            ]
        )

    def test_model_resolution_must_match_canvas(self) -> None:
        report = validate_project_device(
            {
                "canvas": {"width": 800, "height": 480},
                "device_model": "IT7150E",
            },
            catalog=self.catalog,
        )
        self.assertFalse(report["ok"])
        self.assertTrue(any("expects 1024x768" in e for e in report["errors"]))

    def test_unknown_model_lists_canvas_candidates(self) -> None:
        report = validate_project_device(
            {
                "canvas": {"width": 1024, "height": 768},
                "device_model": "NOPE",
            },
            catalog=self.catalog,
        )
        self.assertFalse(report["ok"])
        self.assertTrue(any("IT7150E" in e and "AP70X" in e for e in report["errors"]))

    def test_rotated_canvas_is_accepted(self) -> None:
        report = validate_project_device(
            {
                "canvas": {"width": 768, "height": 1024},
                "device_model": "IT7150E",
                "is_rotate": True,
            },
            catalog=self.catalog,
        )
        self.assertTrue(report["ok"], report["errors"])

    def test_resolved_template_type_suppresses_uncalibrated_warning(self) -> None:
        report = validate_project_device(
            {
                "canvas": {"width": 1024, "height": 768},
                "device_model": "AP70X",
            },
            catalog=self.catalog,
            resolved_device_type=13,
        )
        self.assertTrue(report["ok"])
        self.assertFalse(any("without device_type" in w for w in report["warnings"]))


class TestProjectDeviceWrite(unittest.TestCase):
    def test_explicit_device_type_and_rotation_are_written(self) -> None:
        writer = _RecordingWriter()
        codec = _FakeCodec(_metadata_blob(device_type=10, is_rotate=False))
        warnings: list[str] = []
        report = _apply_project_device(
            writer,
            {"device_type": 13, "is_rotate": True},
            codec=codec,
            out_project=Path("x.hmiproj"),
            qt_major=4,
            warnings=warnings,
        )
        self.assertEqual(warnings, [])
        self.assertIn((-1, "DeviceType", 13, QT_TYPE_INT), writer.calls)
        self.assertIn((-1, "IsRotate", True, QT_TYPE_BOOL), writer.calls)
        self.assertEqual(report["device_type"]["written"], 1)
        self.assertEqual(report["is_rotate"]["written"], 1)

    def test_model_only_preserves_base_device_type(self) -> None:
        writer = _RecordingWriter()
        codec = _FakeCodec(_metadata_blob(device_type=13))
        warnings: list[str] = []
        report = _apply_project_device(
            writer,
            {"device_model": "AP70X"},
            codec=codec,
            out_project=Path("x.hmiproj"),
            qt_major=4,
            warnings=warnings,
        )
        self.assertEqual(writer.calls, [])
        self.assertEqual(report["device_type"]["source"], "device_model_preserved")
        self.assertEqual(report["device_type"]["skipped"], 1)

    def test_missing_device_type_property_warns_without_appending(self) -> None:
        writer = _RecordingWriter()
        blob = encode_property_stream(
            [
                WidgetProperty("Version", QT_TYPE_INT, 0, 1),
                WidgetProperty("ScreenSize", QT_TYPE_QSIZE, 0, (1024, 768)),
            ],
            qt_major=4,
        )
        warnings: list[str] = []
        report = _apply_project_device(
            writer,
            {"device_type": 13},
            codec=_FakeCodec(blob),
            out_project=Path("x.hmiproj"),
            qt_major=4,
            warnings=warnings,
        )
        self.assertEqual(writer.calls, [])
        self.assertEqual(report["device_type"]["failed"], 1)
        self.assertTrue(any("no DeviceType property" in w for w in warnings))


class TestDeviceTemplateRegistry(unittest.TestCase):
    def test_register_list_resolve_and_remove(self) -> None:
        catalog = DeviceCatalog(
            models=[DeviceModel("IT7150E", "IT7000", 1024, 768)]
        )
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"ITP_DATA_DIR": tmp}
        ):
            src = Path(tmp) / "source_project"
            src.mkdir()
            (src / "runtime.ini").write_text("[General]\n", encoding="utf-8")
            (src / "blank.hmiproj").write_bytes(b"not-a-real-project")

            fake_device = {
                "ok": True,
                "device_type": 10,
                "screen_size": [1024, 768],
                "is_rotate": False,
            }
            with patch(
                "itpeasy.app.device_templates.read_project_device",
                return_value=fake_device,
            ):
                registered = register_device_template(
                    "IT7150E",
                    src / "blank.hmiproj",
                    catalog=catalog,
                )
            self.assertTrue(registered["ok"])
            self.assertEqual(registered["device_type"], 10)
            self.assertTrue(Path(registered["template_project"]).is_file())
            self.assertTrue(get_device_templates_dir().is_dir())

            listed = list_device_templates()
            self.assertEqual(listed["count"], 1)
            self.assertTrue(listed["templates"][0]["available"])

            resolved = resolve_device_template("it7150e")
            self.assertIsNotNone(resolved)
            self.assertEqual(resolved["device_type"], 10)

            with self.assertRaises(ValueError):
                with patch(
                    "itpeasy.app.device_templates.read_project_device",
                    return_value=fake_device,
                ):
                    register_device_template(
                        "IT7150E",
                        src / "blank.hmiproj",
                        catalog=catalog,
                    )

            removed = remove_device_template("IT7150E")
            self.assertTrue(removed["ok"])
            self.assertEqual(list_device_templates()["count"], 0)

    def test_resolution_mismatch_is_rejected(self) -> None:
        catalog = DeviceCatalog(
            models=[DeviceModel("ITU7070E", "ITU7000", 800, 480)]
        )
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"ITP_DATA_DIR": tmp}
        ):
            src = Path(tmp) / "source_project"
            src.mkdir()
            (src / "runtime.ini").write_text("[General]\n", encoding="utf-8")
            (src / "blank.hmiproj").write_bytes(b"x")
            with patch(
                "itpeasy.app.device_templates.read_project_device",
                return_value={
                    "ok": True,
                    "device_type": 10,
                    "screen_size": [1024, 768],
                    "is_rotate": False,
                },
            ):
                with self.assertRaises(ValueError):
                    register_device_template(
                        "ITU7070E",
                        src / "blank.hmiproj",
                        catalog=catalog,
                    )


class TestDeviceMcpTools(unittest.TestCase):
    def test_tools_are_registered_and_list_dispatch_works(self) -> None:
        mcp = MCPDispatcher()
        listed = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        )
        assert listed is not None
        names = {tool["name"] for tool in listed["result"]["tools"]}
        self.assertIn("itp_list_device_models", names)
        self.assertIn("itp_register_device_template", names)

        with patch(
            "itpeasy.mcp_server.server.list_device_models",
            return_value={"ok": True, "count": 1, "models": [{"name": "IT7150E"}]},
        ):
            called = mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_list_device_models",
                        "arguments": {"resolution": "1024x768"},
                    },
                }
            )
        assert called is not None
        self.assertFalse(called["result"]["isError"])
        payload = json.loads(called["result"]["content"][0]["text"])
        self.assertEqual(payload["models"][0]["name"], "IT7150E")


class TestDeviceProjectValidation(unittest.TestCase):
    def _spec(self) -> dict:
        return {
            "canvas": {"width": 1024, "height": 768},
            "device_model": "NOPE",
            "screens": [
                {
                    "screen_name": "main",
                    "canvas": {"width": 1024, "height": 768},
                    "widgets": [
                        {"type": "text", "name": "t", "x": 0, "y": 0, "width": 10, "height": 10}
                    ],
                }
            ],
        }

    def test_device_errors_are_merged_into_project_validation(self) -> None:
        from itpeasy.app.validation import validate_project_plan

        with patch(
            "itpeasy.app.validation.resolve_device_type", return_value=None
        ), patch(
            "itpeasy.app.validation.validate_project_device",
            return_value={
                "errors": ["Unknown device_model 'NOPE'."],
                "warnings": ["device catalog unavailable"],
                "ok": False,
                "device_model": "NOPE",
                "device_type": None,
                "resolved_device_type": None,
                "is_rotate": False,
                "canvas": [1024, 768],
            },
        ):
            payload = validate_project_plan(self._spec(), backend="file")
        self.assertFalse(payload["valid"])
        self.assertTrue(
            any(issue["code"] == "DEVICE_MODEL_INVALID" for issue in payload["errors"])
        )
        self.assertTrue(payload["device"]["device_model"] == "NOPE")

    def test_no_device_fields_leave_payload_untouched(self) -> None:
        from itpeasy.app.validation import validate_project_plan

        spec = self._spec()
        spec.pop("device_model")
        payload = validate_project_plan(spec, backend="file")
        self.assertNotIn("device", payload)


class TestProjectNaming(unittest.TestCase):
    def test_project_name_is_written_to_metadata(self) -> None:
        writer = _RecordingWriter()
        warnings: list[str] = []
        report = _apply_project_name(
            writer,
            {"project_name": "MyProject"},
            codec=_FakeCodec(_metadata_blob()),
            out_project=Path("x.hmiproj"),
            qt_major=4,
            warnings=warnings,
        )
        self.assertEqual(warnings, [])
        self.assertIn((-1, "Name", "MyProject", QT_TYPE_QSTRING), writer.calls)
        self.assertEqual(report["written"], 1)

    def test_output_name_renames_copied_project_file(self) -> None:
        from itpeasy.backend.file.rebuild_parts.errors import HmiprojRebuildError

        with tempfile.TemporaryDirectory() as tmp:
            base_dir = Path(tmp) / "donor"
            base_dir.mkdir()
            (base_dir / "donor.hmiproj").write_bytes(b"x")
            (base_dir / "runtime.ini").write_text("[General]\n", encoding="utf-8")
            out = Path(tmp) / "out"
            out_project = _prepare_out_dir(
                base_dir / "donor.hmiproj",
                out,
                force=False,
                output_name="MyProject.hmiproj",
            )
            self.assertEqual(out_project, out / "MyProject.hmiproj")
            self.assertTrue(out_project.is_file())
            self.assertFalse((out / "donor.hmiproj").exists())
            self.assertTrue((out / "runtime.ini").is_file())

            with self.assertRaises(HmiprojRebuildError):
                _prepare_out_dir(
                    base_dir / "donor.hmiproj",
                    Path(tmp) / "bad",
                    force=False,
                    output_name="../escape.hmiproj",
                )

    def test_project_info_names_are_retargeted(self) -> None:
        from itpeasy.app.file_ops import _update_project_info_names

        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            (project_dir / "projectInfo.xml").write_text(
                "﻿<?xml version=\"1.0\" encoding=\"utf-8\"?>\n"
                "<context><Language name=\"zh_CN\">"
                "<projectName>按钮</projectName><projectHint>按钮应用示例</projectHint>"
                "</Language></context>",
                encoding="utf-8",
            )
            result = _update_project_info_names(project_dir, "MyProject")
            self.assertTrue(result["updated"])
            text = (project_dir / "projectInfo.xml").read_text(encoding="utf-8-sig")
            self.assertIn("<projectName>MyProject</projectName>", text)
            self.assertNotIn("按钮应用示例", text)


if __name__ == "__main__":
    unittest.main()