"""Raw/passthrough driver tests (Inovance EIPTagsAccess symbolic addressing).

Covers the explicit ``driver_mode="raw"`` opt-in on :class:`ConnectionSpec`,
``validate_project`` acceptance of symbolic ``LREAL`` / ``REAL`` / ``BOOL``
addresses, ``.hmiproj`` export round-trips, and point-table application to a
project whose real driver is outside the 18 verified PLC families.
"""

from __future__ import annotations

import sqlite3
import unittest

from tests.test_hmiproj_eng_data import _seed_vendor_db

from itpeasy.backend.file.connections import connection_data_blob
from itpeasy.backend.file.eng_export import export_engineering_data_from_connection
from itpeasy.backend.file.tags import TAG_DATA_TYPE_CODES
from itpeasy.dsl.models import (
    ConnectionSpec,
    ProjectSpec,
    ScreenSpec,
    TagSpec,
    WidgetSpec,
)
from itpeasy.dsl.point_table import PointTableError, parse_point_table
from itpeasy.dsl.validator import validate_project

RAW_CONNECTION_NAME = "标签通讯_301_1"
RAW_DRIVER = "EIPTagsAccess"


def _raw_connection_dict(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "name": RAW_CONNECTION_NAME,
        "driver": RAW_DRIVER,
        "driver_mode": "raw",
        "interface": "Ethernet",
    }
    payload.update(overrides)
    return payload


def _raw_project() -> ProjectSpec:
    return ProjectSpec(
        screens=[
            ScreenSpec(
                screen_name="Main",
                widgets=[
                    WidgetSpec(type="text", x=0, y=0, width=40, height=20)
                ],
            )
        ],
        connections=[ConnectionSpec.from_dict(_raw_connection_dict())],
        tags=[
            TagSpec(
                name="Level",
                data_type="Double",
                connection=RAW_CONNECTION_NAME,
                address="LREAL",
            ),
            TagSpec(
                name="Speed",
                data_type="Float",
                connection=RAW_CONNECTION_NAME,
                address="REAL",
            ),
            TagSpec(
                name="Running",
                data_type="Bit",
                connection=RAW_CONNECTION_NAME,
                address="BOOL",
            ),
        ],
    )


class TestRawConnectionModel(unittest.TestCase):
    def test_raw_mode_keeps_driver_and_roundtrips(self) -> None:
        spec = ConnectionSpec.from_dict(_raw_connection_dict())
        self.assertEqual(spec.driver, RAW_DRIVER)
        self.assertEqual(spec.driver_mode, "raw")
        self.assertTrue(spec.is_raw)

        roundtripped = ConnectionSpec.from_dict(spec.to_dict())
        self.assertEqual(roundtripped.driver, RAW_DRIVER)
        self.assertEqual(roundtripped.driver_mode, "raw")
        self.assertEqual(roundtripped.interface, "Ethernet")

    def test_raw_driver_boolean_alias_is_accepted(self) -> None:
        spec = ConnectionSpec.from_dict(
            {
                "name": "Raw",
                "driver": RAW_DRIVER,
                "raw_driver": True,
            }
        )
        self.assertEqual(spec.driver_mode, "raw")
        self.assertEqual(spec.driver, RAW_DRIVER)

    def test_unknown_driver_without_opt_in_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ConnectionSpec.from_dict({"name": "Raw", "driver": RAW_DRIVER})
        with self.assertRaises(ValueError):
            ConnectionSpec.from_dict(
                {"name": "Raw", "driver": RAW_DRIVER, "driver_mode": "loose"}
            )


class TestRawConnectionValidation(unittest.TestCase):
    def test_raw_project_with_symbolic_addresses_validates(self) -> None:
        result = validate_project(_raw_project())
        self.assertTrue(result.valid, msg=[issue.to_dict() for issue in result.errors])
        self.assertEqual(result.errors, [])

    def test_non_raw_unknown_driver_still_errors(self) -> None:
        project = ProjectSpec(
            screens=[
                ScreenSpec(
                    screen_name="Main",
                    widgets=[
                        WidgetSpec(type="text", x=0, y=0, width=40, height=20)
                    ],
                )
            ],
            # Direct construction bypasses from_dict: this must still be caught.
            connections=[ConnectionSpec(name="PLC", driver=RAW_DRIVER)],
            tags=[
                TagSpec(
                    name="Level",
                    data_type="Double",
                    connection="PLC",
                    address="LREAL",
                )
            ],
        )
        result = validate_project(project)
        codes = {issue.code for issue in result.errors}
        self.assertIn("UNSUPPORTED_CONNECTION_DRIVER", codes)
        self.assertFalse(result.valid)

    def test_non_raw_bad_plc_address_still_errors(self) -> None:
        project = ProjectSpec(
            screens=[
                ScreenSpec(
                    screen_name="Main",
                    widgets=[
                        WidgetSpec(type="text", x=0, y=0, width=40, height=20)
                    ],
                )
            ],
            connections=[
                ConnectionSpec(
                    name="PLC", driver="h5u", ip="192.168.1.10"
                )
            ],
            tags=[
                TagSpec(
                    name="Level",
                    data_type="Double",
                    connection="PLC",
                    address="LREAL",
                )
            ],
        )
        result = validate_project(project)
        codes = {issue.code for issue in result.errors}
        self.assertIn("INVALID_TAG_ADDRESS", codes)
        self.assertFalse(result.valid)


class TestRawConnectionExport(unittest.TestCase):
    def _seed_raw_project(self, blob: bytes | None) -> sqlite3.Connection:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        con.execute(
            'INSERT INTO "Connections" (Id, Name, Driver, Data, Interface) '
            "VALUES (?, ?, ?, ?, ?)",
            (7, RAW_CONNECTION_NAME, RAW_DRIVER, blob, "Ethernet"),
        )
        con.execute(
            'INSERT INTO "Tags" '
            "(Id, Name, ConnectionId, DataType, Address, AcquisitionCycleId) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                1,
                "Level",
                7,
                TAG_DATA_TYPE_CODES["Double"][0],
                "LREAL",
                3,
            ),
        )
        return con

    def test_export_roundtrip_preserves_raw_driver_and_address(self) -> None:
        reference_blob = connection_data_blob(
            ConnectionSpec(
                name="Reference", driver="modbus tcp", ip="127.0.0.1"
            )
        )
        con = self._seed_raw_project(reference_blob)
        result = export_engineering_data_from_connection(con)

        self.assertEqual(len(result.connections), 1)
        exported = result.connections[0]
        self.assertEqual(exported["id"], 7)
        self.assertEqual(exported["name"], RAW_CONNECTION_NAME)
        self.assertEqual(exported["driver"], RAW_DRIVER)
        self.assertEqual(exported["driver_mode"], "raw")
        self.assertEqual(exported["interface"], "Ethernet")
        self.assertEqual(result.unsupported_connections, ())

        spec = ConnectionSpec.from_dict(exported)
        self.assertEqual(spec.name, RAW_CONNECTION_NAME)
        self.assertEqual(spec.driver, RAW_DRIVER)
        self.assertEqual(spec.driver_mode, "raw")
        self.assertTrue(spec.is_raw)

        # The symbolic tag address survives the database round-trip verbatim.
        self.assertEqual(len(result.tags), 1)
        self.assertEqual(result.tags[0]["connection"], RAW_CONNECTION_NAME)
        self.assertEqual(result.tags[0]["address"], "LREAL")
        self.assertEqual(result.tags[0]["data_type"], "Double")

    def test_undecodable_blob_stays_unsupported(self) -> None:
        con = self._seed_raw_project(b"not-a-qvariant-map")
        result = export_engineering_data_from_connection(con)

        self.assertEqual(result.connections, ())
        self.assertEqual(len(result.unsupported_connections), 1)
        unsupported = result.unsupported_connections[0]
        self.assertEqual(unsupported["id"], 7)
        self.assertEqual(unsupported["driver"], RAW_DRIVER)
        self.assertIn("could not be decoded", unsupported["reason"])
        self.assertEqual(result.stats["unsupported_connections"], 1)


class TestRawConnectionPointTable(unittest.TestCase):
    def test_existing_raw_connection_resolves_and_keeps_symbolic_addresses(
        self,
    ) -> None:
        csv_text = (
            "name,connection,address,type\n"
            f"Level,{RAW_CONNECTION_NAME},LREAL,Double\n"
            f"Speed,{RAW_CONNECTION_NAME},REAL,Float\n"
            f"Running,{RAW_CONNECTION_NAME},BOOL,Bit\n"
        )
        parsed = parse_point_table(
            csv_text,
            existing_connections={RAW_CONNECTION_NAME: RAW_DRIVER},
        )
        self.assertEqual(
            [(tag["name"], tag["address"]) for tag in parsed.tags],
            [
                ("Level", "LREAL"),
                ("Speed", "REAL"),
                ("Running", "BOOL"),
            ],
        )
        # The database row is authoritative; the raw connection is not
        # re-emitted for the 18-driver-only connection writer.
        self.assertEqual(parsed.connections, [])

    def test_raw_connection_declared_in_point_table_is_accepted(self) -> None:
        parsed = parse_point_table(
            {
                "connections": [_raw_connection_dict()],
                "points": [
                    {
                        "name": "Level",
                        "connection": RAW_CONNECTION_NAME,
                        "type": "Double",
                        "address": "LREAL",
                    }
                ],
            }
        )
        self.assertEqual(len(parsed.connections), 1)
        self.assertEqual(parsed.connections[0]["driver"], RAW_DRIVER)
        self.assertEqual(parsed.connections[0]["driver_mode"], "raw")
        self.assertEqual(parsed.tags[0]["address"], "LREAL")

    def test_non_raw_unknown_driver_in_point_table_is_rejected(self) -> None:
        with self.assertRaises(PointTableError):
            parse_point_table(
                {
                    "connections": [
                        {"name": RAW_CONNECTION_NAME, "driver": RAW_DRIVER}
                    ],
                    "points": [
                        {
                            "name": "Level",
                            "connection": RAW_CONNECTION_NAME,
                            "type": "Double",
                            "address": "LREAL",
                        }
                    ],
                }
            )

    def test_missing_existing_connection_still_reports_unknown(self) -> None:
        with self.assertRaises(PointTableError) as ctx:
            parse_point_table(
                f"name,connection,address,type\nLevel,{RAW_CONNECTION_NAME},LREAL,Double\n"
            )
        self.assertIn("unknown connection", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()