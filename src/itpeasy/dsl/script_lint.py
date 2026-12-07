"""Zero-dependency static guard for vendor QtScript bodies (``ScriptList.Data``).

InoTouchPad wraps every ``ScriptList`` body in ``function <Name>() { ... }`` and
compiles it with a Qt 4.8 QtScript engine (ECMAScript 3/5).  Several constructs
compile *silently wrong* in that pipeline: the editor accepts the text, the
generated ``UserScripts.js`` is broken, and ``runtime.bin`` packaging fails or
the value never reaches the PLC.  This module reproduces the rules verified
against vendor sample projects and turns them into precise, line-numbered
issues so the file backend can refuse a dangerous write before it reaches the
database.

Covered vendor traps (codes are stable for MCP clients):

* ``QTSCRIPT_FOR_HEADER_DECL`` - loop variable declared inside ``for (...)``.
* ``QTSCRIPT_ES6_*`` - ``let`` / ``const`` / arrow / template literal / default
  parameter / destructuring / optional chaining / nullish coalescing / spread.
* ``QTSCRIPT_BIT_STRICT_EQ`` - ``Bit`` tag compared with ``=== 0/1`` or
  ``!== 0/1`` (the runtime value is a JavaScript Boolean, so it is always false).
* ``QTSCRIPT_PAREN_SMARTTAG_ASSIGN`` - ``SmartTags(...) = (...)``.
* ``QTSCRIPT_DYNAMIC_SMARTTAG`` - non-literal ``SmartTags(<expr>)`` argument.
* ``QTSCRIPT_UNKNOWN_SMARTTAG`` - literal tag absent from ``known_tags``.
* ``QTSCRIPT_EXPR_METHOD_CALL`` - ``(a + b).toLowerCase()`` style calls.
* ``QTSCRIPT_STRING_INDEXOF`` - ``name.indexOf(...)`` (vendor flags undefined).
* ``QTSCRIPT_RAW_SMARTTAG_ACCESS`` - uncoerced ``SmartTags(...).length``.
* ``QTSCRIPT_SELF_WRAPPER`` - body re-declaring ``function <Name>()``.
* ``QTSCRIPT_DIRECT_SMARTTAG_ASSIGN`` - tag-to-tag assignment without a temp.
* ``QTSCRIPT_TERNARY_SMARTTAG_ASSIGN`` - ternary RHS without a temp.

Structural guards: ``QTSCRIPT_RESERVED_IDENTIFIER``,
``QTSCRIPT_SMARTTAG_SHADOWED``, ``QTSCRIPT_INVALID_SCRIPT_NAME``,
``QTSCRIPT_INVALID_PARAM``, ``QTSCRIPT_DUPLICATE_PARAM``,
``QTSCRIPT_NON_ASCII_IDENTIFIER``, ``QTSCRIPT_UNBALANCED_BRACKETS`` and
``QTSCRIPT_UNTERMINATED_STRING``.

The checker is intentionally lexical: comments are blanked (line breaks kept)
and string literals keep only their quote delimiters, so example code inside a
comment or a quoted string can never trigger a false positive.  It is a static
pre-flight guard, not a JavaScript parser; regex literals are scanned as code.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
import re
from typing import Any, Sequence

__all__ = [
    "RESERVED_IDENTIFIERS",
    "SMARTTAG_RESERVED_IDENTIFIERS",
    "VENDOR_BUILTIN_SLOTS",
    "ScriptLintIssue",
    "ScriptLintResult",
    "builtin_name_collision",
    "extract_smart_tag_refs",
    "is_valid_script_name",
    "lint_qtscript",
]

#: Names that InoTouchPad's preprocessor rewrites.  Declaring one of them as a
#: ``var`` or parameter silently disables the rewrite for the whole function.
SMARTTAG_RESERVED_IDENTIFIERS = frozenset(
    {"SmartTags", "JS_SmartTags", "JS_SetValue", "JS_GetValue"}
)

#: Built-ins whose shadowing can make an otherwise valid script misbehave.
RESERVED_IDENTIFIERS = frozenset(
    {
        "Array",
        "Boolean",
        "Date",
        "Infinity",
        "JSON",
        "Math",
        "NaN",
        "Number",
        "Object",
        "RegExp",
        "String",
        "arguments",
        "eval",
        "isFinite",
        "isNaN",
        "parseFloat",
        "parseInt",
        "undefined",
    }
)

#: Builtin action slots observed in vendor projects.  ``ScriptList.Name`` must
#: not collide with one of them or the vendor dispatch may resolve the builtin
#: instead of the user script (evidence-backed lower bound from ``tools/scripts.py``).
VENDOR_BUILTIN_SLOTS = frozenset(
    """
    ActivateScreen ActivateScreenByNumber AlarmViewAcknowledgeAlarm
    AlarmViewShowOperatorNotes ClickResetedAlarmBuffer DecreaseValue
    DeleteDataRecord GetDataRecordFromPLC GetDataRecordName
    GetDataRecordTagsFromPLC GetPassword GetUserName HideAllPopups HidePopup
    IncreaseValue InvertBit InvertBitInTag LoadDataRecord LogTagGroup Logoff
    Logon OpenControlPanel PublishTag Random ResetBit SaveDataRecord SetBit
    SetBitInTag SetDataRecordTagsToPLC SetDataRecordToPLC SetLanguage
    SetRecipeTags SetValue ShowLogonDialog ShowPopup
    """.split()
)

_RESERVED_SCRIPT_NAMES = {name.casefold() for name in VENDOR_BUILTIN_SLOTS}

#: ASCII JavaScript identifier used for ``ScriptList.Name`` (vendor wraps the
#: body in ``function <Name>()``, so the name must stay a plain identifier).
_SCRIPT_NAME_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]{0,63}$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")

_STRING_LITERAL_RE = re.compile(r'^(?:"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')$')
_AFTER_STRICT_RE = re.compile(r"[ \t]*(===|!==)[ \t]*(?<![\w$.])(?:0|1)\b")
_BEFORE_STRICT_RE = re.compile(r"(?<![\w$.])(?:0|1)[ \t]*(===|!==)[ \t]*$")

_LINE_CONT_OP_RE = re.compile(
    r"^[ \t]*\r?\n[ \t]*(?:[+\-*/%?<>!=&|^]|\.(?!\s*[A-Za-z_$]))"
)
_ASSIGN_START_RE = re.compile(
    r"(?:^|[\s;,{}(])(var\s+)?([A-Za-z_$][A-Za-z0-9_$]*)\s*"
    r"(?<![=!<>+\-*/%&|^])=(?!=)[ \t]*"
)
_VAR_DOT_RE = re.compile(
    r"(?<![.\w$])([A-Za-z_$][A-Za-z0-9_$]*)\s*\.\s*([A-Za-z_$][A-Za-z0-9_$]*)"
)
_DIRECT_SMARTTAG_DOT_RE = re.compile(
    r"\bSmartTags\s*\([^)]*\)\s*\.\s*([A-Za-z_$][A-Za-z0-9_$]*)"
)
_RAW_SMARTTAG_RHS_RE = re.compile(
    r"\(*[ \t]*SmartTags\s*\([^)]*\)[ \t]*\)*[ \t]*(?=[;,}\)]|\r?\n|$)"
)
_RAW_ALIAS_RHS_RE = re.compile(
    r"\(*[ \t]*([A-Za-z_$][A-Za-z0-9_$]*)[ \t]*\)*[ \t]*(?=[;,}\)]|\r?\n|$)"
)
_PAREN_ASSIGN_RE = re.compile(
    r"\bSmartTags\s*\([^)]*\)\s*(?<![=!<>+\-*/%&|^])=(?!=)[ \t]*\("
)
_DIRECT_ASSIGN_RE = re.compile(
    r"\bSmartTags\s*\([^)]*\)\s*(?<![=!<>+\-*/%&|^])=(?!=)[ \t]*SmartTags\s*\("
)
_TERNARY_ASSIGN_RE = re.compile(
    r"\bSmartTags\s*\([^)]*\)\s*(?<![=!<>+\-*/%&|^])=(?!=)[ \t]*(?!\()"
    r"(?:[^;\r\n{}]*\?[^;\r\n{}]*:|[^\r\n;{}]+\r?\n[ \t]*\?[^;{}]*:)"
)
_EXPR_METHOD_RE = re.compile(
    r"(?<![A-Za-z0-9_$])\([^()]*[+\-?:|&][^()]*\)\s*\.\s*"
    r"(?:toLowerCase|toUpperCase|indexOf|trim|split|replace)\s*\("
)
_INDEXOF_RE = re.compile(
    r"\b[A-Za-z_$][A-Za-z0-9_$]*\s*\.\s*indexOf\s*\("
)
_NON_ASCII_IDENTIFIER_RE = re.compile(
    r"[A-Za-z_$\u0080-\U0010ffff][A-Za-z0-9_$\u0080-\U0010ffff]*"
)
_FOR_HEADER_RE = re.compile(
    r"\bfor\s*\(\s*(var|let|const)\s+([A-Za-z_$][A-Za-z0-9_$]*)"
)
_OPTIONAL_CHAIN_RE = re.compile(r"\?\.(?!\d)")
_NULLISH_RE = re.compile(r"\?\?")
_ARROW_RE = re.compile(r"=>")
_SPREAD_RE = re.compile(r"\.\.\.")
_LET_RE = re.compile(r"\blet\b")
_CONST_RE = re.compile(r"\bconst\b")
_FUNCTION_PARAMS_RE = re.compile(
    r"\bfunction\b\s*([A-Za-z_$][A-Za-z0-9_$]*)?\s*\(([^()]*)\)"
)
_DEFAULT_PARAM_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*[ \t]*=(?!=)")
_DESTRUCTURING_RE = re.compile(
    r"\bvar\s*[\[{]|\bfunction\b[^(]*\([^()]*[\[{]|\b(?:let|const)\s*[\[{]"
)
_VAR_KEYWORD_RE = re.compile(r"\bvar\b")


@dataclass(frozen=True, slots=True)
class ScriptLintIssue:
    """One static-analysis finding, located by 1-based source line."""

    code: str
    severity: str
    line: int
    message: str
    snippet: str = ""
    hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "line": int(self.line),
            "message": self.message,
            "snippet": self.snippet,
            "hint": self.hint,
        }


@dataclass(frozen=True, slots=True)
class ScriptLintResult:
    """Aggregate lint result for one script body."""

    script_name: str
    valid: bool
    issues: tuple[ScriptLintIssue, ...]
    referenced_tags: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "script_name": self.script_name,
            "valid": bool(self.valid),
            "issues": [issue.to_dict() for issue in self.issues],
            "referenced_tags": list(self.referenced_tags),
        }


@dataclass(frozen=True, slots=True)
class _StringToken:
    start: int
    end: int
    quote: str
    content: str
    closed: bool


@dataclass(frozen=True, slots=True)
class _SmartTagCall:
    start: int
    close: int
    literal: str | None
    raw_arg: str


class _LineIndex:
    """Map character offsets to 1-based line numbers and line slices."""

    def __init__(self, text: str) -> None:
        self._starts = [0]
        for match in re.finditer("\n", text):
            self._starts.append(match.end())

    def line_of(self, offset: int) -> int:
        return bisect_right(self._starts, max(0, offset))

    def line_start(self, line: int) -> int:
        if line <= 0:
            return 0
        index = min(line - 1, len(self._starts) - 1)
        return self._starts[index]


def _scan(source: str) -> tuple[str, tuple[_StringToken, ...]]:
    """Blank comments and string bodies while preserving offsets and newlines."""

    chars = list(source)
    tokens: list[_StringToken] = []
    index = 0
    length = len(source)
    while index < length:
        char = source[index]
        if char == "/" and index + 1 < length and source[index + 1] == "/":
            cursor = index + 2
            while cursor < length and source[cursor] not in "\r\n":
                chars[cursor] = " "
                cursor += 1
            index = cursor
            continue
        if char == "/" and index + 1 < length and source[index + 1] == "*":
            cursor = index + 2
            while cursor < length:
                if source[cursor] == "*" and cursor + 1 < length and source[cursor + 1] == "/":
                    for position in range(index, cursor + 2):
                        if chars[position] not in "\r\n":
                            chars[position] = " "
                    index = cursor + 2
                    break
                cursor += 1
            else:
                for position in range(index, length):
                    if chars[position] not in "\r\n":
                        chars[position] = " "
                index = length
            continue
        if char in "\"'`":
            quote = char
            cursor = index + 1
            closed = False
            while cursor < length:
                if source[cursor] == "\\":
                    cursor += 2
                    continue
                if source[cursor] == quote:
                    closed = True
                    break
                cursor += 1
            content_end = min(cursor, length)
            end = min(cursor + 1, length) if closed else length
            for position in range(index + 1, content_end):
                if chars[position] not in "\r\n":
                    chars[position] = " "
            tokens.append(
                _StringToken(
                    start=index,
                    end=end,
                    quote=quote,
                    content=source[index + 1:content_end],
                    closed=closed,
                )
            )
            index = end
            continue
        index += 1
    return "".join(chars), tuple(tokens)


def _find_smarttag_calls(source: str, masked: str) -> tuple[_SmartTagCall, ...]:
    """Locate every ``SmartTags(...)`` call and classify its first argument."""

    calls: list[_SmartTagCall] = []
    for match in re.finditer(r"\bSmartTags\s*\(", masked):
        open_paren = masked.find("(", match.start(), match.end())
        if open_paren < 0:
            continue
        depth = 0
        cursor = open_paren
        close = -1
        while cursor < len(masked):
            char = masked[cursor]
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    close = cursor
                    break
            cursor += 1
        if close < 0:
            continue
        raw_arg = source[open_paren + 1:close].strip()
        literal: str | None = None
        if _STRING_LITERAL_RE.match(raw_arg):
            literal = raw_arg[1:-1]
        calls.append(
            _SmartTagCall(
                start=match.start(), close=close, literal=literal, raw_arg=raw_arg
            )
        )
    return tuple(calls)


def _extract_literal_name(call: _SmartTagCall) -> str | None:
    if call.literal is None or "\\" in call.literal:
        return None
    return call.literal


def extract_smart_tag_refs(source: str) -> tuple[str, ...]:
    """Return unique literal ``SmartTags("Name")`` references in source order.

    Comments and dynamic arguments are ignored; escaped names are not proven.
    """

    masked, _ = _scan(source or "")
    names: list[str] = []
    seen: set[str] = set()
    for call in _find_smarttag_calls(source or "", masked):
        name = _extract_literal_name(call)
        if not name or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return tuple(names)


def is_valid_script_name(name: str) -> bool:
    """True when ``name`` can be wrapped as ``function <name>()`` by the vendor."""

    return isinstance(name, str) and _SCRIPT_NAME_RE.match(name) is not None


def builtin_name_collision(name: str) -> bool:
    """True when ``name`` collides with a vendor builtin action slot."""

    return isinstance(name, str) and name.strip().casefold() in _RESERVED_SCRIPT_NAMES


def _normalize_tag_kind(value: Any) -> str:
    text = str(value).strip().casefold()
    if text in {"bit", "bool", "boolean", "9"}:
        return "bit"
    return "other"


def _snippet(source: str, line_index: _LineIndex, line: int) -> str:
    start = line_index.line_start(line)
    end = source.find("\n", start)
    if end < 0:
        end = len(source)
    text = source[start:end].strip().replace("\t", " ")
    return text[:160]


def _issue(
    source: str,
    line_index: _LineIndex,
    code: str,
    severity: str,
    offset: int,
    message: str,
    hint: str = "",
    *,
    line: int | None = None,
) -> ScriptLintIssue:
    resolved_line = line if line is not None else line_index.line_of(offset)
    return ScriptLintIssue(
        code=code,
        severity=severity,
        line=resolved_line,
        message=message,
        snippet=(
            _snippet(source, line_index, resolved_line)
            if resolved_line > 0
            else ""
        ),
        hint=hint,
    )


# -- individual rule families -------------------------------------------------


def _for_header_issues(
    source: str, masked: str, line_index: _LineIndex
) -> list[ScriptLintIssue]:
    issues: list[ScriptLintIssue] = []
    for match in _FOR_HEADER_RE.finditer(masked):
        keyword = match.group(1)
        name = match.group(2)
        if keyword == "var":
            hint = (
                f"declare 'var {name};' before the loop and use "
                f"'for ({name} = 0; ...)'"
            )
        else:
            hint = (
                f"QtScript has no block-scoped '{keyword}'; declare "
                f"'var {name};' before the loop"
            )
        issues.append(
            _issue(
                source,
                line_index,
                "QTSCRIPT_FOR_HEADER_DECL",
                "error",
                match.start(),
                f"loop variable '{name}' is declared inside the 'for' header; "
                "the vendor QtScript compiler flags it as undefined",
                hint,
            )
        )
    return issues


def _es6_issues(
    source: str,
    masked: str,
    tokens: tuple[_StringToken, ...],
    line_index: _LineIndex,
) -> list[ScriptLintIssue]:
    issues: list[ScriptLintIssue] = []
    simple_rules = (
        (
            "QTSCRIPT_ES6_LET",
            _LET_RE,
            "'let' is not supported by the Qt 4.8 QtScript engine",
            "use 'var'",
        ),
        (
            "QTSCRIPT_ES6_CONST",
            _CONST_RE,
            "'const' is not supported by the Qt 4.8 QtScript engine",
            "use 'var'",
        ),
        (
            "QTSCRIPT_ES6_ARROW",
            _ARROW_RE,
            "arrow functions are ES6 syntax and cannot be compiled",
            "write 'function (a, b) { ... }'",
        ),
        (
            "QTSCRIPT_ES6_OPTIONAL_CHAIN",
            _OPTIONAL_CHAIN_RE,
            "optional chaining ('?.') is ES6+ syntax and cannot be compiled",
            "use explicit null checks (e.g. 'x !== null && x.y')",
        ),
        (
            "QTSCRIPT_ES6_NULLISH",
            _NULLISH_RE,
            "nullish coalescing ('??') is ES6+ syntax and cannot be compiled",
            "use a ternary or explicit null/undefined checks",
        ),
        (
            "QTSCRIPT_ES6_SPREAD",
            _SPREAD_RE,
            "spread/rest syntax ('...') is ES6+ and cannot be compiled",
            "pass explicit arguments or copy values one by one",
        ),
    )
    for code, pattern, message, hint in simple_rules:
        for match in pattern.finditer(masked):
            issues.append(
                _issue(source, line_index, code, "error", match.start(), message, hint)
            )

    for token in tokens:
        if token.quote == "`" and token.closed:
            issues.append(
                _issue(
                    source,
                    line_index,
                    "QTSCRIPT_ES6_TEMPLATE",
                    "error",
                    token.start,
                    "template literals are ES6 syntax and cannot be compiled",
                    "use string concatenation with '+'",
                )
            )

    for match in _FUNCTION_PARAMS_RE.finditer(masked):
        params = match.group(2) or ""
        default = _DEFAULT_PARAM_RE.search(params)
        if default is not None:
            issues.append(
                _issue(
                    source,
                    line_index,
                    "QTSCRIPT_ES6_DEFAULT_PARAM",
                    "error",
                    match.start(2) + default.start(),
                    "default parameter values are ES6 syntax and cannot be compiled",
                    "assign a fallback inside the function body instead",
                )
            )
        if re.search(r"[\[{]", params):
            issues.append(
                _issue(
                    source,
                    line_index,
                    "QTSCRIPT_ES6_DESTRUCTURING",
                    "error",
                    match.start(2),
                    "parameter destructuring is ES6 syntax and cannot be compiled",
                    "accept a plain object value and read its properties",
                )
            )

    for match in _DESTRUCTURING_RE.finditer(masked):
        if re.search(r"[\[{]", match.group(0)[-1:]):
            issues.append(
                _issue(
                    source,
                    line_index,
                    "QTSCRIPT_ES6_DESTRUCTURING",
                    "error",
                    match.start(),
                    "destructuring assignment is ES6 syntax and cannot be compiled",
                    "assign each value to a separate 'var'",
                )
            )
    return issues


def _strict_compare_issues(
    source: str,
    masked: str,
    calls: tuple[_SmartTagCall, ...],
    known_tags: dict[str, str] | None,
    line_index: _LineIndex,
) -> list[ScriptLintIssue]:
    issues: list[ScriptLintIssue] = []

    def _classify(name: str | None) -> str | None:
        if not name:
            return None
        if known_tags is None:
            return "unverified"
        if name not in known_tags:
            return None  # the unknown-tag rule reports this separately
        return _normalize_tag_kind(known_tags[name])

    for call in calls:
        name = _extract_literal_name(call)
        kind = _classify(name)
        if kind in {"other", None}:
            continue
        sites: list[tuple[int, str]] = []
        after = masked[call.close + 1:]
        match = _AFTER_STRICT_RE.match(after)
        if match is not None:
            sites.append((call.close + 1 + match.start(), match.group(1)))
        before = masked[:call.start]
        match = _BEFORE_STRICT_RE.search(before)
        if match is not None:
            sites.append((match.start(), match.group(1)))
        for offset, operator in sites:
            if kind == "bit":
                issues.append(
                    _issue(
                        source,
                        line_index,
                        "QTSCRIPT_BIT_STRICT_EQ",
                        "error",
                        offset,
                        f"Bit tag {name!r} returns Boolean true/false at runtime; "
                        f"'{operator} 0/1' is always false",
                        "use a truthy test ('!SmartTags(...)') or convert first "
                        "('SmartTags(...) ? 1 : 0')",
                    )
                )
            else:
                issues.append(
                    _issue(
                        source,
                        line_index,
                        "QTSCRIPT_BIT_STRICT_EQ_UNVERIFIED",
                        "warning",
                        offset,
                        f"strict '{operator} 0/1' comparison on SmartTags({name!r}) "
                        "is unsafe when this tag is Bit (runtime value is Boolean)",
                        "pass known_tags to verify the tag type, or use a truthy test",
                    )
                )

    # `var flag = SmartTags("BitTag");` followed by `flag === 0/1`.
    by_start = {call.start: call for call in calls}
    for match in re.finditer(
        r"\bvar\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*SmartTags\s*\(", masked
    ):
        call_start = masked.rfind("SmartTags", match.start(), match.end())
        call = by_start.get(call_start)
        if call is None:
            continue
        name = _extract_literal_name(call)
        kind = _classify(name)
        if kind in {"other", None} or not re.match(
            r"^[ \t]*(?:[;,]|\r?\n|$)", masked[call.close + 1:]
        ):
            continue
        variable = match.group(1)
        search_from = call.close + 1
        left = re.compile(
            rf"(?<![\w$.]){re.escape(variable)}\s*(===|!==)\s*"
            r"(?<![\w$.])(?:0|1)\b"
        )
        right = re.compile(
            r"(?<![\w$.])(?:0|1)\s*(===|!==)\s*"
            rf"(?<![\w$.]){re.escape(variable)}(?![\w$])"
        )
        for pattern in (left, right):
            for site in pattern.finditer(masked, search_from):
                if kind == "bit":
                    issues.append(
                        _issue(
                            source,
                            line_index,
                            "QTSCRIPT_BIT_STRICT_EQ",
                            "error",
                            site.start(),
                            f"variable '{variable}' holds Bit tag {name!r}; "
                            f"'{site.group(1)} 0/1' is always false",
                            "test the Boolean directly or convert it to 0/1",
                        )
                    )
                else:
                    issues.append(
                        _issue(
                            source,
                            line_index,
                            "QTSCRIPT_BIT_STRICT_EQ_UNVERIFIED",
                            "warning",
                            site.start(),
                            f"variable '{variable}' may hold a Bit tag {name!r}; "
                            f"'{site.group(1)} 0/1' is unsafe for Booleans",
                            "pass known_tags to verify the tag type",
                        )
                    )
    return issues


def _smarttag_reference_issues(
    source: str,
    masked: str,
    calls: tuple[_SmartTagCall, ...],
    known_tags: dict[str, str] | None,
    line_index: _LineIndex,
) -> list[ScriptLintIssue]:
    issues: list[ScriptLintIssue] = []
    for call in calls:
        if call.literal is None:
            issues.append(
                _issue(
                    source,
                    line_index,
                    "QTSCRIPT_DYNAMIC_SMARTTAG",
                    "error",
                    call.start,
                    "SmartTags(...) argument must be a static string literal; "
                    f"the vendor compiler rejects {call.raw_arg!r}",
                    "unroll the call per tag name",
                )
            )
            continue
        name = _extract_literal_name(call)
        if name is None:
            continue
        if not name:
            issues.append(
                _issue(
                    source,
                    line_index,
                    "QTSCRIPT_EMPTY_SMARTTAG",
                    "error",
                    call.start,
                    "SmartTags('') has an empty tag name and can never resolve",
                    "use a literal name declared in the project tag table",
                )
            )
            continue
        if known_tags is not None and name not in known_tags:
            issues.append(
                _issue(
                    source,
                    line_index,
                    "QTSCRIPT_UNKNOWN_SMARTTAG",
                    "error",
                    call.start,
                    f"SmartTags({name!r}) references a tag that is not declared "
                    "in the project",
                    "declare the tag first or fix the literal name",
                )
            )
    return issues


def _assignment_issues(
    source: str,
    masked: str,
    calls: tuple[_SmartTagCall, ...],
    line_index: _LineIndex,
) -> list[ScriptLintIssue]:
    issues: list[ScriptLintIssue] = []

    for match in _PAREN_ASSIGN_RE.finditer(masked):
        issues.append(
            _issue(
                source,
                line_index,
                "QTSCRIPT_PAREN_SMARTTAG_ASSIGN",
                "error",
                match.start(),
                "SmartTags(...) assigned a parenthesized right-hand side is not "
                "rewritten into JS_SetValue",
                "assign the expression to a temporary var first, then "
                "'SmartTags(...) = tmp;'",
            )
        )

    by_start = {call.start: call for call in calls}
    for match in _DIRECT_ASSIGN_RE.finditer(masked):
        second_start = masked.rfind("SmartTags", match.start(), match.end())
        second = by_start.get(second_start)
        if second is None:
            continue
        tail = masked[second.close + 1:]
        terminated = re.match(r"^[ \t]*(?:[;,}]|$)", tail) is not None
        newline_terminated = (
            re.match(r"^[ \t]*\r?\n", tail) is not None
            and _LINE_CONT_OP_RE.match(tail) is None
        )
        if terminated or newline_terminated:
            issues.append(
                _issue(
                    source,
                    line_index,
                    "QTSCRIPT_DIRECT_SMARTTAG_ASSIGN",
                    "error",
                    match.start(),
                    "direct SmartTags-to-SmartTags assignment is not rewritten "
                    "into JS_SetValue",
                    "copy through a temporary var: "
                    "'var tmp = SmartTags(...); SmartTags(...) = tmp;'",
                )
            )

    for match in _TERNARY_ASSIGN_RE.finditer(masked):
        issues.append(
            _issue(
                source,
                line_index,
                "QTSCRIPT_TERNARY_SMARTTAG_ASSIGN",
                "error",
                match.start(),
                "unparenthesized ternary right-hand side on a SmartTags "
                "assignment is not rewritten into JS_SetValue",
                "assign the ternary to a temporary var first",
            )
        )

    for match in _EXPR_METHOD_RE.finditer(masked):
        issues.append(
            _issue(
                source,
                line_index,
                "QTSCRIPT_EXPR_METHOD_CALL",
                "error",
                match.start(),
                "method call on a parenthesized expression is rejected by the "
                "vendor QtScript compiler",
                "assign the expression to a variable before calling the method",
            )
        )

    for match in _INDEXOF_RE.finditer(masked):
        issues.append(
            _issue(
                source,
                line_index,
                "QTSCRIPT_STRING_INDEXOF",
                "error",
                match.start(),
                "String.prototype.indexOf is flagged as undefined by the vendor "
                "QtScript compiler",
                "use a plain ES5 character loop instead of .indexOf()",
            )
        )
    return issues


def _rhs_end_pos(text: str, start: int) -> int:
    """Approximate the end offset of a JavaScript assignment right-hand side."""

    depth_paren = 0
    depth_bracket = 0
    depth_brace = 0
    index = start
    length = len(text)
    while index < length:
        char = text[index]
        if char == "(":
            depth_paren += 1
        elif char == ")":
            if depth_paren == 0:
                break
            depth_paren -= 1
        elif char == "[":
            depth_bracket += 1
        elif char == "]":
            if depth_bracket > 0:
                depth_bracket -= 1
        elif char == "{":
            depth_brace += 1
        elif char == "}":
            if depth_brace == 0:
                break
            depth_brace -= 1
        elif depth_paren == 0 and depth_bracket == 0 and depth_brace == 0:
            if char in ";,":
                break
            if char in "\r\n":
                if not _LINE_CONT_OP_RE.match(text[index:]):
                    break
        index += 1
    return index


def _raw_smarttag_access_issues(
    source: str, masked: str, line_index: _LineIndex
) -> list[ScriptLintIssue]:
    """Flag uncoerced ``SmartTags(...).prop`` and raw aliases that carry it.

    Port of the vendor-verified rule: coercions such as ``String(SmartTags(x))``
    or ``"" + SmartTags(x)`` are allowed, and a variable stops being "raw" once
    it is reassigned to a non-raw expression at the same or an outer brace depth.
    """

    issues: list[ScriptLintIssue] = []
    for match in _DIRECT_SMARTTAG_DOT_RE.finditer(masked):
        issues.append(
            _issue(
                source,
                line_index,
                "QTSCRIPT_RAW_SMARTTAG_ACCESS",
                "error",
                match.start(),
                f"raw SmartTags(...).{match.group(1)} access aborts vendor script "
                "compilation",
                "coerce first: String(SmartTags(...)) or '\"\" + SmartTags(...)'",
            )
        )

    depths: list[int] = []
    current = 0
    for char in masked:
        if char == "{":
            current += 1
        elif char == "}":
            current = max(0, current - 1)
        depths.append(current)

    def _depth_at(position: int) -> int:
        if position <= 0 or not depths:
            return 0
        return depths[min(position - 1, len(depths) - 1)]

    events: list[tuple[int, int, str, str, Any, int]] = []
    for match in _VAR_DOT_RE.finditer(masked):
        events.append(
            (
                match.start(),
                0,
                "dot",
                match.group(1),
                match.group(0).strip(),
                _depth_at(match.start()),
            )
        )
    for match in _ASSIGN_START_RE.finditer(masked):
        has_var = bool(match.group(1))
        variable = match.group(2)
        rhs_start = match.end()
        rhs_end = _rhs_end_pos(masked, rhs_start)
        rhs_slice = masked[rhs_start:rhs_end]
        assignment_depth = _depth_at(match.start(2))
        is_raw = False
        alias_of: str | None = None
        raw_match = _RAW_SMARTTAG_RHS_RE.match(rhs_slice)
        if raw_match is not None and raw_match.end() == len(rhs_slice):
            is_raw = True
        else:
            alias_match = _RAW_ALIAS_RHS_RE.match(rhs_slice)
            if alias_match is not None and alias_match.end() == len(rhs_slice):
                candidate = alias_match.group(1)
                if candidate not in {
                    "true",
                    "false",
                    "null",
                    "undefined",
                    "NaN",
                    "Infinity",
                }:
                    alias_of = candidate
        events.append(
            (
                rhs_end,
                1,
                "assign",
                variable,
                (is_raw, alias_of, has_var),
                assignment_depth,
            )
        )

    events.sort(key=lambda event: (event[0], event[1]))
    raw_vars: dict[str, int] = {}
    for _position, _priority, kind, variable, payload, event_depth in events:
        if kind == "dot":
            if variable in raw_vars:
                issues.append(
                    _issue(
                        source,
                        line_index,
                        "QTSCRIPT_RAW_SMARTTAG_ACCESS",
                        "error",
                        _position,
                        f"variable '{variable}' still holds a raw SmartTags(...) "
                        f"value at '{payload}'; the vendor compiler aborts",
                        "coerce with String(...) or '\"\" + ...' before using "
                        "properties/methods",
                    )
                )
            continue
        is_raw, alias_of, has_var = payload
        if is_raw or (alias_of is not None and alias_of in raw_vars):
            if has_var:
                raw_vars[variable] = event_depth
            else:
                raw_vars[variable] = min(
                    raw_vars.get(variable, event_depth), event_depth
                )
        elif variable in raw_vars:
            if event_depth <= raw_vars[variable]:
                del raw_vars[variable]
    return issues


def _self_wrapper_issues(
    source: str,
    masked: str,
    script_name: str,
    line_index: _LineIndex,
) -> list[ScriptLintIssue]:
    if not is_valid_script_name(script_name):
        return []
    pattern = re.compile(
        r"\bfunction\s+" + re.escape(script_name) + r"\s*\([^)]*\)\s*\{"
    )
    return [
        _issue(
            source,
            line_index,
            "QTSCRIPT_SELF_WRAPPER",
            "error",
            match.start(),
            f"body re-declares function {script_name!r}; InoTouchPad already "
            "wraps every script body in that function, so it never runs",
            "write bare top-level statements instead of the wrapper",
        )
        for match in pattern.finditer(masked)
    ]


def _split_declarators(chunk: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    for index, char in enumerate(chunk):
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            parts.append(chunk[start:index])
            start = index + 1
    parts.append(chunk[start:])
    return parts


def _declared_identifier_issues(
    source: str,
    masked: str,
    script_name: str,
    params: Sequence[str],
    line_index: _LineIndex,
) -> list[ScriptLintIssue]:
    issues: list[ScriptLintIssue] = []
    seen: set[tuple[str, int]] = set()

    def _check(name: str, offset: int, origin: str, *, line: int | None = None) -> None:
        key = (name, offset)
        if key in seen:
            return
        seen.add(key)
        if name in SMARTTAG_RESERVED_IDENTIFIERS:
            issues.append(
                _issue(
                    source,
                    line_index,
                    "QTSCRIPT_SMARTTAG_SHADOWED",
                    "error",
                    offset,
                    f"{origin} {name!r} shadows the vendor SmartTags rewrite "
                    "helper and disables all SmartTags(...) handling",
                    "rename the local identifier",
                    line=line,
                )
            )
        elif name in RESERVED_IDENTIFIERS:
            issues.append(
                _issue(
                    source,
                    line_index,
                    "QTSCRIPT_RESERVED_IDENTIFIER",
                    "warning",
                    offset,
                    f"{origin} {name!r} shadows a QtScript builtin",
                    "rename the local identifier",
                    line=line,
                )
            )

    for match in _VAR_KEYWORD_RE.finditer(masked):
        index = match.end()
        depth = 0
        cursor = index
        while cursor < len(masked):
            char = masked[cursor]
            if char in "([{":
                depth += 1
            elif char in ")]}":
                if depth == 0 and char == "}":
                    break
                depth = max(0, depth - 1)
            elif char == ";" and depth == 0:
                break
            elif char in "\r\n" and depth == 0:
                if not masked[:cursor].rstrip().endswith(
                    (",", "+", "-", "*", "/", "?", ":", "=")
                ):
                    break
            cursor += 1
        chunk = masked[index:cursor]
        for declarator in _split_declarators(chunk):
            name_match = re.match(r"\s*([A-Za-z_$][A-Za-z0-9_$]*)", declarator)
            if name_match is None:
                continue
            offset = index + name_match.start(1)
            _check(name_match.group(1), offset, "variable")

    for match in _FUNCTION_PARAMS_RE.finditer(masked):
        function_name = match.group(1)
        if function_name:
            _check(function_name, match.start(1), "function")
        params_text = match.group(2) or ""
        search_from = match.start(2)
        for declarator in _split_declarators(params_text):
            name_match = re.match(r"\s*([A-Za-z_$][A-Za-z0-9_$]*)", declarator)
            if name_match is None:
                continue
            offset = search_from + name_match.start(1)
            _check(name_match.group(1), offset, "parameter")

    if script_name and script_name not in {"<script>", "<anonymous>"}:
        if script_name in SMARTTAG_RESERVED_IDENTIFIERS:
            _check(script_name, 0, "script name", line=0)
        elif script_name in RESERVED_IDENTIFIERS:
            _check(script_name, 0, "script name", line=0)

    declared: set[str] = set()
    for position, param in enumerate(params or ()):
        text = str(param).strip()
        offset = 1_000_000 + position
        if not _IDENTIFIER_RE.match(text):
            issues.append(
                _issue(
                    source,
                    line_index,
                    "QTSCRIPT_INVALID_PARAM",
                    "error",
                    offset,
                    f"script parameter {param!r} is not a valid ASCII JavaScript "
                    "identifier",
                    "use a plain identifier such as 'value'",
                    line=0,
                )
            )
            continue
        if text in declared:
            issues.append(
                _issue(
                    source,
                    line_index,
                    "QTSCRIPT_DUPLICATE_PARAM",
                    "error",
                    offset,
                    f"duplicate script parameter {text!r}",
                    "use a unique parameter name",
                    line=0,
                )
            )
        declared.add(text)
        _check(text, offset, "parameter", line=0)
    return issues


def _structural_issues(
    source: str,
    masked: str,
    tokens: tuple[_StringToken, ...],
    line_index: _LineIndex,
) -> list[ScriptLintIssue]:
    issues: list[ScriptLintIssue] = []

    for token in tokens:
        if not token.closed:
            issues.append(
                _issue(
                    source,
                    line_index,
                    "QTSCRIPT_UNTERMINATED_STRING",
                    "error",
                    token.start,
                    "unterminated string literal",
                    "close the quoted string",
                )
            )

    stacks: dict[str, list[int]] = {"(": [], "[": [], "{": []}
    matching = {")": "(", "]": "[", "}": "{"}
    for index, char in enumerate(masked):
        if char in stacks:
            stacks[char].append(index)
        elif char in matching:
            opener = matching[char]
            if not stacks[opener]:
                issues.append(
                    _issue(
                        source,
                        line_index,
                        "QTSCRIPT_UNBALANCED_BRACKETS",
                        "error",
                        index,
                        f"unmatched closing '{char}'",
                        "fix the bracket pairing",
                    )
                )
                return issues
            stacks[opener].pop()
    for opener, positions in stacks.items():
        if positions:
            issues.append(
                _issue(
                    source,
                    line_index,
                    "QTSCRIPT_UNBALANCED_BRACKETS",
                    "error",
                    positions[0],
                    f"unclosed '{opener}'",
                    "fix the bracket pairing",
                )
            )
            break

    for match in _NON_ASCII_IDENTIFIER_RE.finditer(masked):
        candidate = match.group(0)
        if not any(ord(char) > 127 for char in candidate):
            continue
        if candidate == "\ufeff":
            continue
        issues.append(
            _issue(
                source,
                line_index,
                "QTSCRIPT_NON_ASCII_IDENTIFIER",
                "error",
                match.start(),
                f"non-ASCII identifier {candidate!r} is not portable in the "
                "vendor QtScript compiler",
                "rename identifiers to ASCII; keep Chinese text inside strings",
            )
        )
    return issues


# -- public entry point -------------------------------------------------------


def lint_qtscript(
    source: str,
    *,
    script_name: str = "<script>",
    known_tags: dict[str, str] | None = None,
    params: Sequence[str] = (),
) -> ScriptLintResult:
    """Statically check one QtScript body against the vendor trap catalogue.

    ``known_tags`` maps tag name -> data type (``"Bit"`` or any other label).
    When provided, literal ``SmartTags`` references are validated and Bit
    strict-equality misuse becomes an error; when omitted, strict ``0/1``
    comparisons are reported as unverified warnings instead.

    ``params`` is the declared ``ScriptList.Param`` signature.  Signature
    findings use ``line = 0`` because they are not part of the source text.
    """

    text = source if isinstance(source, str) else ""
    masked, tokens = _scan(text)
    line_index = _LineIndex(text)
    issues: list[ScriptLintIssue] = []

    name = str(script_name) if script_name is not None else "<script>"
    if name and name not in {"<script>", "<anonymous>"}:
        if not is_valid_script_name(name):
            issues.append(
                _issue(
                    text,
                    line_index,
                    "QTSCRIPT_INVALID_SCRIPT_NAME",
                    "error",
                    0,
                    f"script name {name!r} is not a valid ASCII JavaScript "
                    "identifier (1..64 chars)",
                    "use letters, digits, '_' or '$', starting with a letter",
                    line=0,
                )
            )
        elif builtin_name_collision(name):
            issues.append(
                _issue(
                    text,
                    line_index,
                    "QTSCRIPT_BUILTIN_NAME_COLLISION",
                    "error",
                    0,
                    f"script name {name!r} collides with a vendor builtin action "
                    "slot and may dispatch the builtin instead",
                    "prefix the script name with a project-specific marker",
                    line=0,
                )
            )

    calls = _find_smarttag_calls(text, masked)
    issues.extend(_for_header_issues(text, masked, line_index))
    issues.extend(_es6_issues(text, masked, tokens, line_index))
    issues.extend(_strict_compare_issues(text, masked, calls, known_tags, line_index))
    issues.extend(_smarttag_reference_issues(text, masked, calls, known_tags, line_index))
    issues.extend(_assignment_issues(text, masked, calls, line_index))
    issues.extend(_raw_smarttag_access_issues(text, masked, line_index))
    issues.extend(_self_wrapper_issues(text, masked, name, line_index))
    issues.extend(
        _declared_identifier_issues(text, masked, name, params, line_index)
    )
    issues.extend(_structural_issues(text, masked, tokens, line_index))

    unique: dict[tuple[str, int, str], ScriptLintIssue] = {}
    for issue in issues:
        unique.setdefault((issue.code, issue.line, issue.message), issue)
    ordered = tuple(
        sorted(unique.values(), key=lambda item: (item.line, item.code, item.message))
    )

    referenced: list[str] = []
    seen_refs: set[str] = set()
    for call in calls:
        tag_name = _extract_literal_name(call)
        if not tag_name or tag_name in seen_refs:
            continue
        seen_refs.add(tag_name)
        referenced.append(tag_name)

    return ScriptLintResult(
        script_name=name,
        valid=not any(issue.severity == "error" for issue in ordered),
        issues=ordered,
        referenced_tags=tuple(referenced),
    )