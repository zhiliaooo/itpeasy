"""v0.4 Wave 2 tests: QtScript 9-trap linter + ScriptList/Schedulers codec.

The offline half uses a stdlib in-memory SQLite database created with the
verified V1R7C03SPC2 column sets, so it needs no vendor DLL.  The live half
writes an encrypted project copy through the M0 plaintext bridge and skips when
InoTouchPad / ``sqlite3.dll`` is unavailable.
"""

from __future__ import annotations

import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path

from itpeasy.backend.file.codec import (
    HmiprojCodecError,
    NativeSqliteCodec,
    discover_default_base_project,
)
from itpeasy.backend.file.scripts import (
    HmiprojScriptError,
    SCHEDULER_EVENTS,
    SchedulerRecord,
    decode_params,
    decode_script_body,
    encode_script_body,
    read_scripts,
    read_schedulers,
    write_scripts,
    write_scripts_to_hmiproj,
    write_schedulers,
)
from itpeasy.dsl.script_lint import (
    extract_smart_tag_refs,
    lint_qtscript,
)

#: Verified vendor column sets (V1R7C03SPC2, ``examples/`` projects).
VENDOR_SCHEMA = """
CREATE TABLE "ScriptList" (
    "Id" INTEGER PRIMARY KEY,
    "Name" TEXT,
    "Param" TEXT,
    "Comment" TEXT DEFAULT '',
    "Data" BLOB,
    "FolderId" INTEGER DEFAULT -1,
    "Password" BLOB
);
CREATE TABLE "Schedulers" (
    "Name" TEXT,
    "Event" TEXT,
    "Description" TEXT,
    "Id" INTEGER PRIMARY KEY,
    "Comment" TEXT DEFAULT '',
    "EventId" INTEGER,
    "SortId" REAL
);
CREATE TABLE "function" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "TableId" INTEGER,
    "Sender" INTEGER,
    "Signal" TEXT,
    "Slot" TEXT,
    "Args" TEXT
);
CREATE TABLE "Tags" (
    "Id" INTEGER PRIMARY KEY,
    "Name" TEXT,
    "DataType" INTEGER
);
CREATE TABLE "Tags_Array" (
    "Id" INTEGER,
    "Name" TEXT,
    "DataType" INTEGER
);
INSERT INTO "Tags" ("Id", "Name", "DataType") VALUES (1, 'Flag', 9);
INSERT INTO "Tags" ("Id", "Name", "DataType") VALUES (2, 'Speed', 3);
INSERT INTO "Tags_Array" ("Id", "Name", "DataType") VALUES (3, 'Arr[0]', 3);
"""


def build_db(*, with_script_table: bool = True) -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    schema = VENDOR_SCHEMA
    if not with_script_table:
        schema = """
CREATE TABLE "function" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT, "TableId" INTEGER,
    "Sender" INTEGER, "Signal" TEXT, "Slot" TEXT, "Args" TEXT);
CREATE TABLE "Tags" ("Id" INTEGER PRIMARY KEY, "Name" TEXT, "DataType" INTEGER);
"""
    con.executescript(schema)
    return con


def issue_codes(result) -> list[tuple[str, int]]:
    return [(issue.code, issue.line) for issue in result.issues]


class TestQtScriptLint(unittest.TestCase):
    def test_for_header_declarations_are_rejected(self) -> None:
        trap = "for (var i = 0; i < 3; i++) {\n  value = i;\n}"
        result = lint_qtscript(trap)
        self.assertFalse(result.valid)
        self.assertIn(("QTSCRIPT_FOR_HEADER_DECL", 1), issue_codes(result))
        for keyword in ("let", "const"):
            other = lint_qtscript(f"for ({keyword} i = 0; i < 3; i++) {{}}")
            self.assertIn(
                "QTSCRIPT_FOR_HEADER_DECL",
                [code for code, _line in issue_codes(other)],
            )

    def test_hoisted_loop_variable_passes(self) -> None:
        source = "var i;\nfor (i = 0; i < 3; i++) {\n  value = i;\n}"
        result = lint_qtscript(source)
        self.assertTrue(result.valid)
        self.assertEqual(result.issues, ())

    def test_es6_families_are_rejected_with_precise_lines(self) -> None:
        cases = [
            ("QTSCRIPT_ES6_LET", 1, "let x = 1;"),
            ("QTSCRIPT_ES6_CONST", 1, "const x = 1;"),
            ("QTSCRIPT_ES6_ARROW", 2, "var f = function () {};\nvar g = (a) => a;"),
            ("QTSCRIPT_ES6_TEMPLATE", 1, "var s = `hello ${name}`;"),
            ("QTSCRIPT_ES6_DEFAULT_PARAM", 1, "function f(a = 1) { return a; }"),
            ("QTSCRIPT_ES6_DESTRUCTURING", 1, "var {a, b} = obj;"),
            ("QTSCRIPT_ES6_DESTRUCTURING", 2, "var list = [1];\nvar [first] = list;"),
            ("QTSCRIPT_ES6_OPTIONAL_CHAIN", 1, "var v = obj?.value;"),
            ("QTSCRIPT_ES6_NULLISH", 1, "var v = a ?? b;"),
            ("QTSCRIPT_ES6_SPREAD", 1, "run(...args);"),
        ]
        for code, line, source in cases:
            with self.subTest(code=code, source=source):
                result = lint_qtscript(source)
                self.assertFalse(result.valid)
                self.assertIn((code, line), issue_codes(result))

    def test_es5_equivalents_pass(self) -> None:
        source = (
            "var x = 1;\n"
            "var obj = { value: 2 };\n"
            "var f = function (a, b) { return a + b; };\n"
            "var g = function (a) { return a === undefined ? 0 : a; };\n"
            "var s = 'hi ' + x;\n"
            "var v = obj.value;\n"
        )
        result = lint_qtscript(source)
        self.assertTrue(result.valid, result.to_dict())
        self.assertEqual(result.issues, ())

    def test_bit_strict_equality_is_an_error_only_for_known_bit_tags(self) -> None:
        source = (
            "var v = 0;\n"
            'if (SmartTags("Flag") === 1) { v = 1; }\n'
            'if (SmartTags("Flag") !== 0) { v = 2; }\n'
        )
        result = lint_qtscript(
            source, known_tags={"Flag": "Bit", "Speed": "Word"}
        )
        self.assertFalse(result.valid)
        bit_issues = [
            issue for issue in result.issues
            if issue.code == "QTSCRIPT_BIT_STRICT_EQ"
        ]
        self.assertEqual([issue.line for issue in bit_issues], [2, 3])

    def test_bit_strict_equality_ignores_non_bit_and_alias_form(self) -> None:
        non_bit = lint_qtscript(
            'if (SmartTags("Speed") === 1) { x = 1; }',
            known_tags={"Flag": "Bit", "Speed": "Word"},
        )
        self.assertTrue(non_bit.valid)
        alias = lint_qtscript(
            'var flag = SmartTags("Flag");\nif (flag === 1) { x = 1; }',
            known_tags={"Flag": "Bit"},
        )
        self.assertFalse(alias.valid)
        self.assertIn(("QTSCRIPT_BIT_STRICT_EQ", 2), issue_codes(alias))

    def test_bit_strict_equality_without_known_tags_is_an_unverified_warning(self) -> None:
        result = lint_qtscript('if (SmartTags("Flag") === 1) { x = 1; }')
        self.assertTrue(result.valid)
        self.assertEqual(
            [(issue.code, issue.severity) for issue in result.issues],
            [("QTSCRIPT_BIT_STRICT_EQ_UNVERIFIED", "warning")],
        )

    def test_dynamic_smarttag_arguments_are_rejected(self) -> None:
        for source in (
            'SmartTags(prefix + "Tag");',
            "SmartTags(getName());",
            "SmartTags();",
        ):
            with self.subTest(source=source):
                result = lint_qtscript(source)
                self.assertFalse(result.valid)
                self.assertIn(
                    "QTSCRIPT_DYNAMIC_SMARTTAG",
                    [code for code, _line in issue_codes(result)],
                )

    def test_unknown_smarttag_literal_is_rejected_when_known_tags_supplied(self) -> None:
        result = lint_qtscript(
            'var v = SmartTags("Missing");',
            known_tags={"Flag": "Bit", "Arr[0]": "Word"},
        )
        self.assertFalse(result.valid)
        self.assertIn(("QTSCRIPT_UNKNOWN_SMARTTAG", 1), issue_codes(result))
        known = lint_qtscript(
            'var v = SmartTags("Arr[0]");',
            known_tags={"Flag": "Bit", "Arr[0]": "Word"},
        )
        self.assertTrue(known.valid)

    def test_smarttag_assignment_reshape_traps(self) -> None:
        cases = [
            ("QTSCRIPT_PAREN_SMARTTAG_ASSIGN", 'var tmp = 1;\nSmartTags("A") = (tmp);'),
            ("QTSCRIPT_DIRECT_SMARTTAG_ASSIGN", 'SmartTags("A") = SmartTags("B");'),
            ("QTSCRIPT_TERNARY_SMARTTAG_ASSIGN", 'SmartTags("A") = c ? 1 : 2;'),
        ]
        for code, source in cases:
            with self.subTest(code=code):
                result = lint_qtscript(source)
                self.assertFalse(result.valid)
                self.assertIn(
                    code, [item for item, _line in issue_codes(result)]
                )
        safe = (
            'var tmp = condition ? 1 : 2;\n'
            'SmartTags("A") = tmp;\n'
            'var other = SmartTags("B");\n'
            'SmartTags("A") = other + 1;'
        )
        self.assertTrue(lint_qtscript(safe).valid)

    def test_expression_method_and_indexof_traps(self) -> None:
        bad_expr = lint_qtscript('var s = (a + b).toLowerCase();')
        self.assertFalse(bad_expr.valid)
        self.assertIn(("QTSCRIPT_EXPR_METHOD_CALL", 1), issue_codes(bad_expr))
        good_expr = lint_qtscript(
            "var s = a + b;\ns = s.toLowerCase();"
        )
        self.assertTrue(good_expr.valid)
        bad_index = lint_qtscript('var i = name.indexOf("x");')
        self.assertFalse(bad_index.valid)
        self.assertIn(("QTSCRIPT_STRING_INDEXOF", 1), issue_codes(bad_index))

    def test_raw_smarttag_dot_access_and_coercions(self) -> None:
        direct = lint_qtscript('var n = SmartTags("A").length;')
        self.assertFalse(direct.valid)
        self.assertIn(("QTSCRIPT_RAW_SMARTTAG_ACCESS", 1), issue_codes(direct))
        alias = lint_qtscript(
            'var s = SmartTags("A");\nvar n = s.length;'
        )
        self.assertFalse(alias.valid)
        self.assertIn(("QTSCRIPT_RAW_SMARTTAG_ACCESS", 2), issue_codes(alias))
        coerced = lint_qtscript(
            'var a = String(SmartTags("A")).length;\n'
            'var b = ("x" + SmartTags("B")).length;'
        )
        self.assertTrue(coerced.valid, coerced.to_dict())

    def test_self_wrapper_is_rejected(self) -> None:
        result = lint_qtscript(
            "function Init_1() {\n  return 1;\n}", script_name="Init_1"
        )
        self.assertFalse(result.valid)
        self.assertIn(("QTSCRIPT_SELF_WRAPPER", 1), issue_codes(result))
        other = lint_qtscript(
            "function helper() {\n  return 1;\n}", script_name="Init_1"
        )
        self.assertTrue(other.valid)

    def test_reserved_and_non_ascii_identifiers(self) -> None:
        shadow = lint_qtscript("var SmartTags = 1;")
        self.assertFalse(shadow.valid)
        self.assertIn(("QTSCRIPT_SMARTTAG_SHADOWED", 1), issue_codes(shadow))
        builtin = lint_qtscript("var Math = 1;")
        self.assertTrue(builtin.valid)
        self.assertEqual(
            [(issue.code, issue.severity) for issue in builtin.issues],
            [("QTSCRIPT_RESERVED_IDENTIFIER", "warning")],
        )
        non_ascii = lint_qtscript("变量 = 1;")
        self.assertFalse(non_ascii.valid)
        self.assertIn(
            ("QTSCRIPT_NON_ASCII_IDENTIFIER", 1), issue_codes(non_ascii)
        )

    def test_invalid_script_name_params_and_brackets(self) -> None:
        bad_name = lint_qtscript("var x = 1;", script_name="1 bad")
        self.assertFalse(bad_name.valid)
        self.assertIn(("QTSCRIPT_INVALID_SCRIPT_NAME", 0), issue_codes(bad_name))
        bad_param = lint_qtscript("var x = 1;", params=["1bad"])
        self.assertFalse(bad_param.valid)
        self.assertIn(("QTSCRIPT_INVALID_PARAM", 0), issue_codes(bad_param))
        duplicate = lint_qtscript("var x = 1;", params=["a", "a"])
        self.assertIn(("QTSCRIPT_DUPLICATE_PARAM", 0), issue_codes(duplicate))
        unbalanced = lint_qtscript("if (true) {\n  x = 1;\n")
        self.assertFalse(unbalanced.valid)
        self.assertIn(
            ("QTSCRIPT_UNBALANCED_BRACKETS", 1), issue_codes(unbalanced)
        )

    def test_comments_and_string_literals_do_not_trigger_false_positives(self) -> None:
        source = (
            "// for (var i = 0; i < 2; i++) SmartTags(\"X\") === 1\n"
            "/* SmartTags(\"A\") = (1); let y = 1; const z = 2;\n"
            "   var s = SmartTags(\"B\").length; */\n"
            "var text = 'for (var j = 0; j < 2; j++) { let q = 1; }';\n"
            "var example = \"SmartTags('Missing') = (x ? 1 : 2);\";\n"
            "var ok = 1;\n"
        )
        result = lint_qtscript(source)
        self.assertTrue(result.valid, result.to_dict())
        self.assertEqual(result.issues, ())

    def test_extract_smart_tag_refs_is_ordered_unique_and_comment_safe(self) -> None:
        source = (
            'var a = SmartTags("B"); // SmartTags("C")\n'
            'var b = SmartTags("A");\n'
            'var c = SmartTags("B");\n'
            "var d = SmartTags(expr);\n"
        )
        self.assertEqual(extract_smart_tag_refs(source), ("B", "A"))
        result = lint_qtscript(
            source, known_tags={"A": "Word", "B": "Word"}
        )
        self.assertEqual(result.referenced_tags, ("B", "A"))

    def test_result_to_dict_contract(self) -> None:
        result = lint_qtscript("var x = 1;")
        payload = result.to_dict()
        self.assertEqual(payload["script_name"], "<script>")
        self.assertTrue(payload["valid"])
        self.assertEqual(payload["issues"], [])
        self.assertEqual(payload["referenced_tags"], [])


class TestScriptListCodec(unittest.TestCase):
    def setUp(self) -> None:
        self.con = build_db()

    def tearDown(self) -> None:
        self.con.close()

    def test_write_and_read_roundtrip_with_params_and_quotes(self) -> None:
        scripts = [
            {
                "name": "Init_1",
                "body": (
                    "var i;\n"
                    "for (i = 0; i < 3; i++) {\n"
                    '  SmartTags("Speed") = i;\n'
                    "}"
                ),
                "params": ["start", "stop"],
                "comment": "中文注释 \"double\" 'single' \\ backslash",
            },
            {
                "name": "Toggle_Flag",
                "body": 'SmartTags("Flag") = !SmartTags("Flag");',
                "comment": "",
            },
        ]
        ids = write_scripts(
            self.con,
            scripts,
            known_tags={"Flag": "Bit", "Speed": "Word"},
        )
        self.assertEqual(ids, {"Init_1": 1, "Toggle_Flag": 2})
        records = read_scripts(self.con)
        self.assertEqual([record.name for record in records], ["Init_1", "Toggle_Flag"])
        self.assertEqual(records[0].script_id, 1)
        self.assertEqual(records[0].params, ("start", "stop"))
        self.assertEqual(
            records[0].comment, "中文注释 \"double\" 'single' \\ backslash"
        )
        self.assertIn("\r\n", records[0].body)
        self.assertNotIn("\n", records[0].body.replace("\r\n", ""))
        self.assertEqual(
            records[1].body, 'SmartTags("Flag") = !SmartTags("Flag");'
        )
        self.assertEqual(records[1].folder_id, -1)

        row = self.con.execute(
            'SELECT "Data", "Param", "FolderId", "Password" FROM "ScriptList" '
            'WHERE "Name" = ?', ("Init_1",)
        ).fetchone()
        blob = bytes(row[0])
        self.assertEqual(
            struct.unpack(">I", blob[:4])[0], len(blob) - 4
        )
        self.assertTrue(blob[4:].decode("utf-16-be").endswith("}"))
        self.assertEqual(row[1], '["start","stop"]')
        self.assertEqual(row[2], -1)
        self.assertIsNone(row[3])

    def test_upsert_keeps_id_and_updates_body(self) -> None:
        first = write_scripts(
            self.con, [{"name": "Init_1", "body": "var x = 1;"}]
        )
        second = write_scripts(
            self.con,
            [{"name": "Init_1", "body": "var x = 2;", "comment": "v2"}],
        )
        self.assertEqual(first, second)
        self.assertEqual(self.con.execute('SELECT COUNT(*) FROM "ScriptList"').fetchone()[0], 1)
        record = read_scripts(self.con)[0]
        self.assertEqual(record.body, "var x = 2;")
        self.assertEqual(record.comment, "v2")

    def test_replace_existing_removes_stale_scripts_and_bindings(self) -> None:
        write_scripts(
            self.con,
            [
                {"name": "Keep", "body": "var x = 1;"},
                {"name": "Stale", "body": "var y = 2;"},
            ],
        )
        write_schedulers(
            self.con,
            [{"name": "Tick", "event": "seconds", "interval": 1, "script": "Stale"}],
        )
        write_scripts(
            self.con,
            [{"name": "Keep", "body": "var x = 3;"}],
            replace_existing=True,
        )
        self.assertEqual([record.name for record in read_scripts(self.con)], ["Keep"])
        self.assertEqual(
            self.con.execute(
                'SELECT COUNT(*) FROM "function" WHERE "Slot" = ?', ("Stale",)
            ).fetchone()[0],
            0,
        )
        self.assertEqual(read_schedulers(self.con), [])

    def test_strict_lint_rejects_without_writing(self) -> None:
        self.con.execute(
            'INSERT INTO "ScriptList" ("Id", "Name", "Data") VALUES (1, ?, ?)',
            ("Existing", encode_script_body("var x = 1;")),
        )
        before = self.con.execute('SELECT COUNT(*) FROM "ScriptList"').fetchone()[0]
        with self.assertRaises(HmiprojScriptError) as caught:
            write_scripts(
                self.con,
                [{"name": "Bad", "body": "for (var i = 0; i < 3; i++) {}"}],
            )
        message = str(caught.exception)
        self.assertIn("QTSCRIPT_FOR_HEADER_DECL", message)
        self.assertIn("line 1", message)
        self.assertIn("nothing was written", message)
        after = self.con.execute('SELECT COUNT(*) FROM "ScriptList"').fetchone()[0]
        self.assertEqual(before, after)
        self.assertEqual(
            self.con.execute(
                'SELECT COUNT(*) FROM "ScriptList" WHERE "Name" = ?', ("Bad",)
            ).fetchone()[0],
            0,
        )

    def test_non_strict_lint_writes_risky_script(self) -> None:
        ids = write_scripts(
            self.con,
            [{"name": "Bad", "body": "for (var i = 0; i < 3; i++) {}"}],
            strict_lint=False,
        )
        self.assertEqual(ids, {"Bad": 1})
        self.assertEqual(read_scripts(self.con)[0].name, "Bad")

    def test_duplicate_invalid_and_reserved_names_are_rejected(self) -> None:
        with self.assertRaises(HmiprojScriptError):
            write_scripts(
                self.con,
                [
                    {"name": "Dup", "body": "var x = 1;"},
                    {"name": "Dup", "body": "var y = 2;"},
                ],
            )
        with self.assertRaises(HmiprojScriptError):
            write_scripts(self.con, [{"name": "1 bad", "body": "var x = 1;"}])
        with self.assertRaises(HmiprojScriptError):
            write_scripts(self.con, [{"name": "GetPassword", "body": "var x = 1;"}])

    def test_missing_table_degrades_reads_and_rejects_writes(self) -> None:
        con = build_db(with_script_table=False)
        try:
            self.assertEqual(read_scripts(con), [])
            with self.assertRaises(HmiprojScriptError):
                write_scripts(con, [{"name": "X", "body": "var x = 1;"}])
        finally:
            con.close()

    def test_body_and_param_decoders_reject_corruption(self) -> None:
        with self.assertRaises(HmiprojScriptError):
            decode_script_body(struct.pack(">I", 99) + b"\x00\x41")
        with self.assertRaises(HmiprojScriptError):
            decode_script_body(None)
        self.assertEqual(decode_params(None), ())
        self.assertEqual(decode_params('["a","b"]'), ("a", "b"))
        self.assertEqual(decode_params("a,b"), ("a", "b"))
        self.assertEqual(decode_params('["中文"]'), ("中文",))


class TestSchedulersCodec(unittest.TestCase):
    def setUp(self) -> None:
        self.con = build_db()

    def tearDown(self) -> None:
        self.con.close()

    def test_scheduler_rows_and_function_bindings_roundtrip(self) -> None:
        self.assertEqual(SCHEDULER_EVENTS["seconds"], ("X秒", 1))
        self.assertEqual(SCHEDULER_EVENTS["startup"], ("启动", 12))
        write_scripts(
            self.con,
            [
                {"name": "Init_1", "body": "var x = 1;"},
                {"name": "OnDaily", "body": "var y = 2;"},
            ],
        )
        script_ids = {"Init_1": 1, "OnDaily": 2}
        scheduler_ids = write_schedulers(
            self.con,
            [
                {
                    "name": "Tick",
                    "event": "seconds",
                    "interval": 2.5,
                    "script": "Init_1",
                    "comment": "every 2.5s",
                },
                {
                    "name": "Daily_Start",
                    "event": "daily",
                    "time": "08:30",
                    "script": "OnDaily",
                },
                {
                    "name": "Heartbeat",
                    "event": "minute",
                    "script": "Init_1",
                },
            ],
            script_ids=script_ids,
        )
        self.assertEqual(
            scheduler_ids, {"Tick": 1, "Daily_Start": 2, "Heartbeat": 3}
        )
        rows = self.con.execute(
            'SELECT "Id", "Name", "Event", "Description", "EventId", "SortId" '
            'FROM "Schedulers" ORDER BY "Id"'
        ).fetchall()
        self.assertEqual(rows[0][2:5], ("X秒", "2.5#", 1))
        self.assertEqual(rows[1][2:5], ("每天", "08:30#-1", 4))
        self.assertEqual(rows[2][2:5], ("每分钟", None, 2))
        functions = self.con.execute(
            'SELECT "TableId", "Sender", "Signal", "Slot", "Args" '
            'FROM "function" ORDER BY "Id"'
        ).fetchall()
        self.assertEqual(
            functions,
            [
                (-1, 1, "triggered()", "Init_1", "()"),
                (-1, 2, "triggered()", "OnDaily", "()"),
                (-1, 3, "triggered()", "Init_1", "()"),
            ],
        )
        records = read_schedulers(self.con)
        self.assertEqual(
            [record.event for record in records],
            ["seconds", "daily", "minute"],
        )
        self.assertEqual(records[0].description, "2.5#")
        self.assertEqual(records[0].comment, "every 2.5s")
        self.assertEqual(
            records[0].actions,
            ({"signal": "triggered()", "slot": "Init_1", "args": "()"},),
        )
        self.assertEqual(
            SchedulerRecord.to_dict(records[1])["event_id"], 4
        )

    def test_tag_action_writes_setvalue_args(self) -> None:
        write_schedulers(
            self.con,
            [
                {
                    "name": "StartupSpeed",
                    "event": "startup",
                    "tag": "Speed",
                    "value": 42,
                }
            ],
            tag_ids={"Speed": 2},
        )
        row = self.con.execute(
            'SELECT "TableId", "Signal", "Slot", "Args" FROM "function"'
        ).fetchone()
        self.assertEqual(row, (-1, "triggered()", "SetValue", "(Speed#2%1,42)"))
        record = read_schedulers(self.con)[0]
        self.assertEqual(record.event, "startup")
        self.assertEqual(record.event_id, 12)
        self.assertEqual(record.description, "")
        self.assertEqual(record.actions[0]["slot"], "SetValue")

    def test_vendor_label_is_accepted_and_read_back_canonical(self) -> None:
        write_scripts(self.con, [{"name": "Init_1", "body": "var x = 1;"}])
        write_schedulers(
            self.con,
            [{"name": "Tick", "event": "X秒", "interval": 1, "script": "Init_1"}],
        )
        record = read_schedulers(self.con)[0]
        self.assertEqual(record.event, "seconds")
        self.assertEqual(record.event_id, 1)
        self.assertEqual(record.description, "1#")

    def test_unknown_script_and_tag_are_rejected(self) -> None:
        with self.assertRaises(HmiprojScriptError):
            write_schedulers(
                self.con,
                [{"name": "Tick", "event": "seconds", "interval": 1, "script": "Nope"}],
            )
        with self.assertRaises(HmiprojScriptError):
            write_schedulers(
                self.con,
                [{"name": "Start", "event": "startup", "tag": "Nope", "value": 1}],
            )

    def test_singleton_system_events_are_rejected_twice(self) -> None:
        write_schedulers(
            self.con,
            [{"name": "Boot", "event": "startup", "script": "Init_1"}],
            script_ids={"Init_1": 1},
        )
        # A non-singleton scheduler must still be accepted while "Boot" exists.
        write_schedulers(
            self.con,
            [{"name": "Tick", "event": "seconds", "interval": 1, "script": "Init_1"}],
            script_ids={"Init_1": 1},
        )
        with self.assertRaises(HmiprojScriptError):
            write_schedulers(
                self.con,
                [{"name": "Boot2", "event": "startup", "script": "Init_1"}],
                script_ids={"Init_1": 1},
            )
        with self.assertRaises(HmiprojScriptError):
            write_schedulers(
                self.con,
                [
                    {"name": "A", "event": "startup", "script": "Init_1"},
                    {"name": "B", "event": "startup", "script": "Init_1"},
                ],
                script_ids={"Init_1": 1},
            )

    def test_duplicate_names_and_bad_events_are_rejected(self) -> None:
        with self.assertRaises(HmiprojScriptError):
            write_schedulers(
                self.con,
                [
                    {"name": "Dup", "event": "minute", "script": "Init_1"},
                    {"name": "Dup", "event": "minute", "script": "Init_1"},
                ],
                script_ids={"Init_1": 1},
            )
        with self.assertRaises(HmiprojScriptError):
            write_schedulers(
                self.con,
                [{"name": "Bad", "event": "hourly", "script": "Init_1"}],
                script_ids={"Init_1": 1},
            )

    def test_upsert_scheduler_replaces_function_rows_idempotently(self) -> None:
        write_scripts(self.con, [{"name": "Init_1", "body": "var x = 1;"}])
        first = write_schedulers(
            self.con,
            [{"name": "Tick", "event": "seconds", "interval": 1, "script": "Init_1"}],
        )
        second = write_schedulers(
            self.con,
            [{"name": "Tick", "event": "seconds", "interval": 3, "script": "Init_1"}],
        )
        self.assertEqual(first, second)
        self.assertEqual(
            self.con.execute('SELECT COUNT(*) FROM "Schedulers"').fetchone()[0], 1
        )
        self.assertEqual(
            self.con.execute('SELECT COUNT(*) FROM "function"').fetchone()[0], 1
        )
        self.assertEqual(read_schedulers(self.con)[0].description, "3#")

    def test_interval_and_time_validation(self) -> None:
        for item in (
            {"name": "A", "event": "seconds", "interval": 0.05, "script": "Init_1"},
            {"name": "B", "event": "seconds", "interval": 61, "script": "Init_1"},
            {"name": "C", "event": "seconds", "script": "Init_1"},
            {"name": "D", "event": "daily", "time": "25:00", "script": "Init_1"},
            {"name": "E", "event": "daily", "script": "Init_1"},
        ):
            with self.subTest(item=item):
                with self.assertRaises(HmiprojScriptError):
                    write_schedulers(
                        self.con, [item], script_ids={"Init_1": 1}
                    )

    def test_missing_table_degrades_reads(self) -> None:
        con = sqlite3.connect(":memory:")
        con.execute(
            'CREATE TABLE "function" ("Id" INTEGER PRIMARY KEY, "TableId" INTEGER, '
            '"Sender" INTEGER, "Signal" TEXT, "Slot" TEXT, "Args" TEXT)'
        )
        try:
            self.assertEqual(read_schedulers(con), [])
            with self.assertRaises(HmiprojScriptError):
                write_schedulers(
                    con,
                    [{"name": "Tick", "event": "minute", "script": "Init_1"}],
                    script_ids={"Init_1": 1},
                )
        finally:
            con.close()


class TestLiveScriptsWrite(unittest.TestCase):
    """Encrypted rebuild through the M0 plaintext bridge (vendor DLL required)."""

    def _skip_reason(self) -> str | None:
        if discover_default_base_project() is None:
            return "no installed InoTouchPad examples found"
        try:
            NativeSqliteCodec()
        except HmiprojCodecError as exc:
            return f"vendor sqlite3.dll unavailable: {exc}"
        return None

    def test_write_scripts_and_schedulers_to_encrypted_copy(self) -> None:
        reason = self._skip_reason()
        if reason:
            self.skipTest(reason)
        from itpeasy.backend.file.header import is_encrypted

        base = discover_default_base_project()
        assert base is not None
        codec = NativeSqliteCodec()
        with tempfile.TemporaryDirectory(prefix="itpeasy_scripts_live_") as tmp:
            out = Path(tmp) / "scripts.hmiproj"
            result = write_scripts_to_hmiproj(
                base,
                out,
                scripts=[
                    {
                        "name": "Wave2_Init",
                        "body": (
                            "var i;\n"
                            "for (i = 0; i < 3; i++) {\n"
                            '  SmartTags("Speed") = i * 10;\n'
                            "}"
                        ),
                        "params": ["start"],
                        "comment": "v0.4 live",
                    },
                    {
                        "name": "Wave2_Toggle",
                        "body": 'SmartTags("Flag") = !SmartTags("Flag");',
                    },
                ],
                schedulers=[
                    {
                        "name": "Wave2_Tick",
                        "event": "seconds",
                        "interval": 1,
                        "script": "Wave2_Init",
                    }
                ],
                known_tags={"Speed": "Word", "Flag": "Bit"},
            )
            self.assertEqual(result.scripts_written, 2)
            self.assertEqual(result.schedulers_written, 1)
            self.assertTrue(out.is_file())
            self.assertTrue(is_encrypted(out.read_bytes()[:16]))
            self.assertTrue(codec.verify_encrypted(out))

            with codec.open_working_db(out, write=False) as con:
                self.assertEqual(
                    con.execute("PRAGMA integrity_check").fetchone()[0], "ok"
                )
                scripts = {record.name: record for record in read_scripts(con)}
                self.assertEqual(
                    scripts["Wave2_Init"].body.replace("\r\n", "\n"),
                    "var i;\nfor (i = 0; i < 3; i++) {\n  "
                    'SmartTags("Speed") = i * 10;\n}',
                )
                self.assertEqual(scripts["Wave2_Init"].params, ("start",))
                self.assertEqual(scripts["Wave2_Init"].comment, "v0.4 live")
                schedulers = {record.name: record for record in read_schedulers(con)}
                tick = schedulers["Wave2_Tick"]
                self.assertEqual(tick.event, "seconds")
                self.assertEqual(tick.description, "1#")
                self.assertEqual(tick.actions[0]["slot"], "Wave2_Init")
                self.assertEqual(tick.actions[0]["args"], "()")

    def test_strict_lint_failure_leaves_output_absent(self) -> None:
        reason = self._skip_reason()
        if reason:
            self.skipTest(reason)
        base = discover_default_base_project()
        assert base is not None
        with tempfile.TemporaryDirectory(prefix="itpeasy_scripts_lint_") as tmp:
            out = Path(tmp) / "rejected.hmiproj"
            with self.assertRaises(HmiprojScriptError):
                write_scripts_to_hmiproj(
                    base,
                    out,
                    scripts=[
                        {"name": "Bad", "body": "for (var i = 0; i < 3; i++) {}"}
                    ],
                )
            self.assertFalse(out.exists())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()