"""Regression tests for short/full variable lookup, TagList groups, and info lists.

The vendor stores PLC globals under their full symbolic name
(``Application.HMI.rAccTimeHigh``) while the ITP editor and users refer to the
short name (``rAccTimeHigh``).  These tests lock the shared resolver, the
``itp_hmiproj_info`` overview, export group metadata, and the write-path group
preservation rules against a stdlib in-memory SQLite database.
"""

from __future__ import annotations

import sqlite3
import unittest

from itpeasy.backend.file.eng_export import export_tags
from itpeasy.backend.file.tags import (
    DEFAULT_TAG_GROUP_ID,
    match_tag_names,
    resolve_tag_name,
    summarize_tags,
    tag_catalog,
    tag_name_matches,
    write_tags,
)
from itpeasy.dsl.models import TagSpec

VENDOR_SCHEMA = """
CREATE TABLE "Connections" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "Name" TEXT,
    "Driver" TEXT,
    "Online" INTEGER DEFAULT 1,
    "Data" BLOB,
    "Comment" TEXT DEFAULT '',
    "oldDriver" TEXT,
    "Interface" TEXT,
    "PLCAddress" TEXT,
    "Other" INTEGER DEFAULT 10,
    "SortId" REAL,
    "TagsTree" BLOB,
    "Enabled" INTEGER DEFAULT 1
);
CREATE TABLE "Cycles" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "CycleTime" INTEGER,
    "CycleUnit" INTEGER,
    "Name" TEXT,
    "Comment" TEXT DEFAULT '',
    "SortId" REAL
);
CREATE TABLE "Tags" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "Name" TEXT,
    "ConnectionId" INTEGER DEFAULT 0,
    "DataType" INTEGER DEFAULT 3,
    "Length" INTEGER DEFAULT 2,
    "ArrayCount" INTEGER DEFAULT 1,
    "Address" TEXT DEFAULT ('<No address>'),
    "AcquisitionCycleId" INTEGER DEFAULT 3,
    "AcquisitionMode" INTEGER DEFAULT 1,
    "DataLogId" INTEGER DEFAULT -1,
    "LoggingCycleId" INTEGER DEFAULT 3,
    "LoggingAcquisitionMode" INTEGER DEFAULT 2,
    "UpperLimit" TEXT DEFAULT ('<No limit>#0'),
    "UpperLimitAlarm" TEXT DEFAULT ('0#-1'),
    "LowerLimit" TEXT DEFAULT ('<No limit>#0'),
    "LowerLimitAlarm" TEXT DEFAULT ('0#-1'),
    "LinearScaling" INTEGER DEFAULT 0,
    "UpperPLCScalingValue" INTEGER DEFAULT 10,
    "LowerPLCScalingValue" INTEGER DEFAULT 0,
    "UpperHMIScalingValue" INTEGER DEFAULT 100,
    "LowerHMIScalingValue" INTEGER DEFAULT 0,
    "StartValue" TEXT DEFAULT '',
    "Retain" INTEGER DEFAULT 0,
    "Driver" TEXT DEFAULT '<Internal tag>',
    "GroupId" INTEGER DEFAULT 2,
    "Comment" TEXT DEFAULT '',
    "SortId" REAL,
    "IndexTagId" INTEGER DEFAULT -1
);
CREATE TABLE "Tags_Array" (
    "Id" INTEGER,
    "Name" TEXT,
    "ConnectionId" INTEGER DEFAULT 0,
    "DataType" INTEGER DEFAULT 3,
    "Length" INTEGER DEFAULT 2,
    "ArrayCount" INTEGER DEFAULT 1,
    "Address" TEXT DEFAULT ('<No address>'),
    "AcquisitionCycleId" INTEGER DEFAULT 3,
    "AcquisitionMode" INTEGER DEFAULT 1,
    "DataLogId" INTEGER DEFAULT -1,
    "LoggingCycleId" INTEGER DEFAULT 3,
    "LoggingAcquisitionMode" INTEGER DEFAULT 2,
    "UpperLimit" TEXT DEFAULT ('<No limit>#0'),
    "UpperLimitAlarm" TEXT DEFAULT ('0#-1'),
    "LowerLimit" TEXT DEFAULT ('<No limit>#0'),
    "LowerLimitAlarm" TEXT DEFAULT ('0#-1'),
    "LinearScaling" INTEGER DEFAULT 0,
    "UpperPLCScalingValue" INTEGER DEFAULT 10,
    "LowerPLCScalingValue" INTEGER DEFAULT 0,
    "UpperHMIScalingValue" INTEGER DEFAULT 100,
    "LowerHMIScalingValue" INTEGER DEFAULT 0,
    "StartValue" TEXT DEFAULT '',
    "Retain" INTEGER DEFAULT 0,
    "Driver" TEXT DEFAULT '<Internal tag>',
    "GroupId" INTEGER DEFAULT 2,
    "Comment" TEXT DEFAULT '',
    "SortId" REAL,
    "IndexTagId" INTEGER DEFAULT -1
);
CREATE TABLE "TagList" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "Name" TEXT,
    "FolderId" INTEGER DEFAULT -1,
    "RecordId" INTEGER DEFAULT -1,
    "LogCycle" INTEGER DEFAULT 3,
    "LogType" INTEGER DEFAULT 1,
    "LogTags" BLOB,
    "Password" BLOB,
    "ConnectionId" INTEGER DEFAULT -1
);
"""


def _seed(*, taglist: bool = True) -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.executescript(VENDOR_SCHEMA)
    con.executemany(
        'INSERT INTO "Connections" (Id, Name, Driver) VALUES (?, ?, ?)',
        [(-1, "<Undefined>", ""), (0, "<Internal tag>", "<Internal tag>")],
    )
    con.executemany(
        'INSERT INTO "Cycles" (Id, CycleTime, CycleUnit, Name) VALUES (?, ?, ?, ?)',
        [(-1, 1, 1, "<Undefined>"), (3, 1, 1, "1s")],
    )
    con.execute(
        'INSERT INTO "Tags" (Id, Name, ConnectionId) VALUES (-1, "<Undefined>", -2)'
    )
    if taglist:
        con.executemany(
            'INSERT INTO "TagList" (Id, Name) VALUES (?, ?)',
            [(-1, "<Undefined>"), (2, "变量组_2"), (301, "标签变量组_301")],
        )
    con.executemany(
        'INSERT INTO "Tags" '
        '(Id, Name, DataType, Address, GroupId, Length) VALUES (?, ?, ?, ?, ?, ?)',
        [
            (1, "Application.HMI.rAccTimeHigh", 7, "REAL", 301, 4),
            (2, "Application.HMI.fMainMotorRatedTorque", 8, "LREAL", 301, 8),
            (3, "Application.g_IO.di_Emergency", 9, "BOOL", 2, 1),
            (4, "Application.HMI.axMotor1Dir[1]", 9, "BOOL", 301, 1),
        ],
    )
    con.commit()
    return con


class TestTagNameLookup(unittest.TestCase):
    def test_full_name_matches_exactly(self) -> None:
        self.assertTrue(
            tag_name_matches("Application.HMI.rAccTimeHigh", "Application.HMI.rAccTimeHigh")
        )
        self.assertTrue(
            tag_name_matches("Application.HMI.rAccTimeHigh", "application.hmi.racctimehigh")
        )

    def test_short_name_matches_dot_suffix(self) -> None:
        self.assertTrue(tag_name_matches("Application.HMI.rAccTimeHigh", "rAccTimeHigh"))
        self.assertTrue(tag_name_matches("Application.g_IO.di_Emergency", "di_Emergency"))
        self.assertFalse(tag_name_matches("Application.HMI.rAccTimeHigh", "AccTimeHigh"))

    def test_short_name_without_index_matches_array_element(self) -> None:
        self.assertTrue(
            tag_name_matches("Application.HMI.axMotor1Dir[1]", "axMotor1Dir")
        )
        self.assertTrue(
            tag_name_matches("Application.HMI.axMotor1Dir[1]", "axMotor1Dir[1]")
        )

    def test_resolve_returns_full_name_and_case_insensitive(self) -> None:
        names = [
            "Application.HMI.rAccTimeHigh",
            "Application.HMI.fMainMotorRatedTorque",
        ]
        self.assertEqual(
            resolve_tag_name(names, "racctimehigh"),
            "Application.HMI.rAccTimeHigh",
        )
        self.assertEqual(
            resolve_tag_name(names, "Application.HMI.fMainMotorRatedTorque"),
            "Application.HMI.fMainMotorRatedTorque",
        )

    def test_resolve_ambiguous_short_name_lists_candidates(self) -> None:
        names = ["Application.A.Speed", "Application.B.Speed"]
        with self.assertRaises(Exception) as caught:
            resolve_tag_name(names, "Speed")
        self.assertIn("ambiguous", str(caught.exception))
        self.assertIn("Application.A.Speed", str(caught.exception))

    def test_exact_match_wins_over_suffix_match(self) -> None:
        names = ["Speed", "Application.HMI.Speed"]
        self.assertEqual(match_tag_names(names, "Speed"), ["Speed"])


class TestTagSummary(unittest.TestCase):
    def test_info_summary_includes_names_counts_and_group_names(self) -> None:
        con = _seed()
        self.addCleanup(con.close)
        summary = summarize_tags(con, limit=10)
        self.assertEqual(summary["count"], 4)
        self.assertEqual(summary["returned"], 4)
        self.assertFalse(summary["truncated"])
        self.assertIn("Application.HMI.rAccTimeHigh", summary["names"])
        items = {item["name"]: item for item in summary["items"]}
        self.assertEqual(items["Application.HMI.rAccTimeHigh"]["tag_id"], 1)
        self.assertEqual(items["Application.HMI.rAccTimeHigh"]["data_type"], "Float")
        self.assertEqual(items["Application.HMI.rAccTimeHigh"]["group_id"], 301)
        self.assertEqual(
            items["Application.HMI.rAccTimeHigh"]["group_name"], "标签变量组_301"
        )
        groups = {group["group_id"]: group for group in summary["groups"]}
        self.assertEqual(groups[301]["tag_count"], 3)
        self.assertEqual(groups[301]["group_name"], "标签变量组_301")

    def test_info_summary_accepts_short_name_query(self) -> None:
        con = _seed()
        self.addCleanup(con.close)
        summary = summarize_tags(con, query="fMainMotorRatedTorque")
        self.assertEqual(summary["matched"], 1)
        self.assertEqual(
            summary["names"], ["Application.HMI.fMainMotorRatedTorque"]
        )

    def test_info_summary_pages_without_losing_total(self) -> None:
        con = _seed()
        self.addCleanup(con.close)
        summary = summarize_tags(con, offset=1, limit=2)
        self.assertEqual(summary["count"], 4)
        self.assertEqual(summary["returned"], 2)
        self.assertTrue(summary["truncated"])


class TestExportGroups(unittest.TestCase):
    def test_export_tags_carries_group_id_and_name(self) -> None:
        con = _seed()
        self.addCleanup(con.close)
        tags, warnings = export_tags(con)
        self.assertEqual(warnings, [])
        by_name = {tag["name"]: tag for tag in tags}
        entry = by_name["Application.HMI.rAccTimeHigh"]
        self.assertEqual(entry["group_id"], 301)
        self.assertEqual(entry["group_name"], "标签变量组_301")
        self.assertEqual(by_name["Application.g_IO.di_Emergency"]["group_name"], "变量组_2")
        # The group keys are additive: TagSpec still parses the exported dict.
        self.assertIsInstance(TagSpec.from_dict(entry), TagSpec)

    def test_export_tags_group_missing_degrades_to_null_name(self) -> None:
        con = _seed()
        self.addCleanup(con.close)
        con.execute('UPDATE "Tags" SET GroupId=999 WHERE Id=1')
        con.commit()
        tags, warnings = export_tags(con)
        entry = next(tag for tag in tags if tag["name"] == "Application.HMI.rAccTimeHigh")
        self.assertEqual(entry["group_id"], 999)
        self.assertIsNone(entry["group_name"])
        self.assertTrue(any("GroupId 999" in warning for warning in warnings))


class TestWriteTagsGroups(unittest.TestCase):
    def test_update_preserves_existing_group(self) -> None:
        con = _seed()
        self.addCleanup(con.close)
        ids = write_tags(
            con,
            [TagSpec(name="rAccTimeHigh", data_type="float", comment="updated")],
        )
        self.assertEqual(ids["rAccTimeHigh"], 1)
        row = con.execute(
            'SELECT Name, GroupId, Comment FROM "Tags" WHERE Id=1'
        ).fetchone()
        self.assertEqual(row, ("Application.HMI.rAccTimeHigh", 301, "updated"))

    def test_short_name_updates_existing_full_name_row(self) -> None:
        con = _seed()
        self.addCleanup(con.close)
        write_tags(con, [TagSpec(name="rAccTimeHigh", data_type="float")])
        count = con.execute(
            'SELECT COUNT(*) FROM "Tags" WHERE lower(Name) LIKE "%racctimehigh"'
        ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_new_tag_uses_explicit_group_name_or_id(self) -> None:
        con = _seed()
        self.addCleanup(con.close)
        notes: list[str] = []
        write_tags(
            con,
            [
                TagSpec(name="ByGroupName", data_type="word", group="标签变量组_301"),
                TagSpec(name="ByGroupId", data_type="word", group=2),
            ],
            notes=notes,
        )
        rows = dict(
            con.execute(
                'SELECT Name, GroupId FROM "Tags" WHERE Name IN (?, ?)',
                ("ByGroupName", "ByGroupId"),
            ).fetchall()
        )
        self.assertEqual(rows, {"ByGroupName": 301, "ByGroupId": 2})
        self.assertFalse(any("without 'group'" in note for note in notes))

    def test_new_tag_defaults_and_records_note(self) -> None:
        con = _seed()
        self.addCleanup(con.close)
        notes: list[str] = []
        write_tags(
            con,
            [TagSpec(name="DefaultGroup", data_type="word")],
            notes=notes,
        )
        group_id = con.execute(
            'SELECT GroupId FROM "Tags" WHERE Name=?', ("DefaultGroup",)
        ).fetchone()[0]
        self.assertEqual(group_id, DEFAULT_TAG_GROUP_ID)
        self.assertTrue(any("default GroupId=2" in note for note in notes))

    def test_missing_group_degrades_to_default_with_note(self) -> None:
        con = _seed()
        self.addCleanup(con.close)
        notes: list[str] = []
        write_tags(
            con,
            [TagSpec(name="UnknownGroup", data_type="word", group=999)],
            notes=notes,
        )
        group_id = con.execute(
            'SELECT GroupId FROM "Tags" WHERE Name=?', ("UnknownGroup",)
        ).fetchone()[0]
        self.assertEqual(group_id, DEFAULT_TAG_GROUP_ID)
        self.assertTrue(any("not present in 'TagList'" in note for note in notes))

    def test_project_without_taglist_keeps_vendor_default(self) -> None:
        con = _seed(taglist=False)
        self.addCleanup(con.close)
        notes: list[str] = []
        write_tags(
            con,
            [TagSpec(name="NoTagList", data_type="word")],
            notes=notes,
        )
        group_id = con.execute(
            'SELECT GroupId FROM "Tags" WHERE Name=?', ("NoTagList",)
        ).fetchone()[0]
        self.assertEqual(group_id, DEFAULT_TAG_GROUP_ID)


class TestTagCatalogAliases(unittest.TestCase):
    def test_catalog_aliases_are_opt_in_and_unambiguous(self) -> None:
        con = _seed()
        self.addCleanup(con.close)
        exact = tag_catalog(con)
        self.assertNotIn("rAccTimeHigh", exact)
        aliased = tag_catalog(con, include_aliases=True)
        self.assertEqual(aliased["rAccTimeHigh"]["id"], 1)
        self.assertEqual(
            aliased["rAccTimeHigh"]["group_name"], "标签变量组_301"
        )


if __name__ == "__main__":
    unittest.main()
