"""Cached 32-bit C# bridge compilation and execution for vendor ``sqlite3.dll``.

Eliminates per-call ``Add-Type`` C# compilation overhead (and avoids spawning
PowerShell on the fast path) by caching content-addressed compiled assemblies
under ``get_cache_dir()`` (``%LOCALAPPDATA%\\itpeasy\\cache`` by default):

1. **Tier 1 (fast path)**: A tiny 32-bit x86 .NET Framework helper executable
   (``sqlite_bridge_x86_<hash>.exe``) compiled once via ``csc.exe /platform:x86``.
   Direct invocation runs in ~40 ms instead of ~1-11 s.
2. **Tier 2 (PowerShell + cached DLL fallback)**: Used when the caller passed
   an explicit ``powershell_path``, when ``csc.exe`` is unavailable, or if the
   cached executable cannot be built or executed (e.g. AppLocker policy).
   PowerShell loads ``sqlite_bridge_lib_<hash>.dll`` via ``Add-Type -Path``.
3. **Tier 3 (in-memory PowerShell fallback)**: Built into the PowerShell script;
   if the cached DLL cannot be written or loaded, falls back to in-memory
   ``Add-Type -TypeDefinition``.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from typing import Any
import uuid

from itpeasy.paths import get_cache_dir

_CSHARP_CORE_SOURCE = r"""using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public static class ItpeasyKernel32
{
    [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool SetDllDirectory(string lpPathName);
}

public static class ItpeasySqlite
{
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    public delegate int SqliteCallback(IntPtr userData, int argc, IntPtr argv, IntPtr colNames);

    [DllImport("sqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    public static extern int sqlite3_open_v2(byte[] filename, out IntPtr db, int flags, IntPtr vfs);

    [DllImport("sqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    public static extern int sqlite3_key(IntPtr db, byte[] key, int keylen);

    [DllImport("sqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    public static extern int sqlite3_rekey(IntPtr db, byte[] key, int keylen);

    [DllImport("sqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    public static extern int sqlite3_exec(IntPtr db, byte[] sql, SqliteCallback callback, IntPtr userData, out IntPtr errmsg);

    [DllImport("sqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    public static extern int sqlite3_close_v2(IntPtr db);

    [DllImport("sqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    public static extern IntPtr sqlite3_errmsg(IntPtr db);

    [DllImport("sqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    public static extern void sqlite3_free(IntPtr p);

    private static string Utf8(IntPtr p)
    {
        if (p == IntPtr.Zero) return null;
        int len = 0;
        while (Marshal.ReadByte(p, len) != 0) len++;
        byte[] buffer = new byte[len];
        Marshal.Copy(p, buffer, 0, len);
        return Encoding.UTF8.GetString(buffer);
    }

    public static string Esc(string s)
    {
        if (s == null) return "null";
        StringBuilder sb = new StringBuilder();
        sb.Append('"');
        foreach (char c in s)
        {
            switch (c)
            {
                case '"': sb.Append("\\\""); break;
                case '\\': sb.Append("\\\\"); break;
                case '\b': sb.Append("\\b"); break;
                case '\f': sb.Append("\\f"); break;
                case '\n': sb.Append("\\n"); break;
                case '\r': sb.Append("\\r"); break;
                case '\t': sb.Append("\\t"); break;
                default:
                    if (c < 0x20) sb.Append("\\u").Append(((int)c).ToString("x4"));
                    else sb.Append(c);
                    break;
            }
        }
        sb.Append('"');
        return sb.ToString();
    }

    private static byte[] Utf8Z(string text)
    {
        return Encoding.UTF8.GetBytes(text + "\0");
    }

    public static string Execute(string dbPath, string key, int openFlags, string[] statements, bool continueOnError)
    {
        IntPtr db = IntPtr.Zero;
        int rc = sqlite3_open_v2(Utf8Z(dbPath), out db, openFlags, IntPtr.Zero);
        if (rc != 0)
        {
            string openError = db != IntPtr.Zero
                ? "sqlite3_open_v2 rc=" + rc + ": " + Utf8(sqlite3_errmsg(db))
                : "sqlite3_open_v2 rc=" + rc;
            if (db != IntPtr.Zero) sqlite3_close_v2(db);
            return "{\"ok\":false,\"error\":" + Esc(openError) + ",\"results\":[]}";
        }

        byte[] keyBytes = Encoding.UTF8.GetBytes(key);
        rc = sqlite3_key(db, keyBytes, keyBytes.Length);
        if (rc != 0)
        {
            string keyError = "sqlite3_key rc=" + rc + ": " + Utf8(sqlite3_errmsg(db));
            sqlite3_close_v2(db);
            return "{\"ok\":false,\"error\":" + Esc(keyError) + ",\"results\":[]}";
        }

        List<string> parts = new List<string>();
        string fatal = null;
        foreach (string statement in statements)
        {
            List<string[]> rows = new List<string[]>();
            SqliteCallback callback = delegate(IntPtr userData, int argc, IntPtr argv, IntPtr colNames)
            {
                string[] row = new string[argc];
                for (int i = 0; i < argc; i++)
                {
                    row[i] = Utf8(Marshal.ReadIntPtr(argv, i * IntPtr.Size));
                }
                rows.Add(row);
                return 0;
            };

            IntPtr errmsg = IntPtr.Zero;
            int execRc = sqlite3_exec(db, Utf8Z(statement), callback, IntPtr.Zero, out errmsg);
            string statementError = null;
            if (execRc != 0)
            {
                statementError = "rc=" + execRc + ": "
                    + (errmsg != IntPtr.Zero ? Utf8(errmsg) : Utf8(sqlite3_errmsg(db)));
            }
            if (errmsg != IntPtr.Zero) sqlite3_free(errmsg);

            StringBuilder one = new StringBuilder();
            one.Append("{\"rows\":[");
            for (int r = 0; r < rows.Count; r++)
            {
                if (r > 0) one.Append(',');
                one.Append('[');
                string[] row = rows[r];
                for (int c = 0; c < row.Length; c++)
                {
                    if (c > 0) one.Append(',');
                    one.Append(Esc(row[c]));
                }
                one.Append(']');
            }
            one.Append(']');
            if (statementError != null) one.Append(",\"error\":").Append(Esc(statementError));
            one.Append('}');
            parts.Add(one.ToString());

            if (statementError != null && !continueOnError)
            {
                fatal = statementError;
                break;
            }
        }

        sqlite3_close_v2(db);
        string payload = "{\"ok\":" + (fatal == null ? "true" : "false")
            + ",\"error\":" + (fatal == null ? "null" : Esc(fatal))
            + ",\"results\":[" + string.Join(",", parts.ToArray()) + "]}";
        return payload;
    }

    private static string CheckIntegrity(IntPtr db)
    {
        List<string> rows = new List<string>();
        SqliteCallback cb = delegate(IntPtr userData, int argc, IntPtr argv, IntPtr colNames)
        {
            if (argc > 0) rows.Add(Utf8(Marshal.ReadIntPtr(argv, 0)));
            return 0;
        };
        IntPtr errmsg = IntPtr.Zero;
        int rc = sqlite3_exec(db, Utf8Z("PRAGMA integrity_check;"), cb, IntPtr.Zero, out errmsg);
        string errText = errmsg != IntPtr.Zero ? Utf8(errmsg) : null;
        if (errmsg != IntPtr.Zero) sqlite3_free(errmsg);
        if (rc != 0)
            return "integrity_check rc=" + rc + ": " + (errText ?? Utf8(sqlite3_errmsg(db)));
        if (rows.Count != 1 || rows[0] != "ok")
            return "integrity_check failed: " + string.Join(" | ", rows.ToArray());
        return null;
    }

    private static string RunConvertStep(string dbPath, string key, string mode)
    {
        int openFlags = (mode == "verify" || mode == "verify_plain") ? 1 : 2;
        IntPtr db = IntPtr.Zero;
        int rc = sqlite3_open_v2(Utf8Z(dbPath), out db, openFlags, IntPtr.Zero);
        if (rc != 0)
        {
            string openErr = db != IntPtr.Zero
                ? "sqlite3_open_v2 rc=" + rc + ": " + Utf8(sqlite3_errmsg(db))
                : "sqlite3_open_v2 rc=" + rc;
            if (db != IntPtr.Zero) sqlite3_close_v2(db);
            return openErr;
        }
        try
        {
            byte[] keyBytes = Encoding.UTF8.GetBytes(key);
            if (mode == "decrypt" || mode == "verify")
            {
                rc = sqlite3_key(db, keyBytes, keyBytes.Length);
                if (rc != 0) return "sqlite3_key rc=" + rc + ": " + Utf8(sqlite3_errmsg(db));
                string integrityErr = CheckIntegrity(db);
                if (integrityErr != null) return integrityErr;
                if (mode == "decrypt")
                {
                    rc = sqlite3_rekey(db, null, 0);
                    if (rc != 0) return "sqlite3_rekey(NULL) rc=" + rc + ": " + Utf8(sqlite3_errmsg(db));
                }
            }
            else if (mode == "encrypt")
            {
                string integrityErr = CheckIntegrity(db);
                if (integrityErr != null) return integrityErr;
                rc = sqlite3_rekey(db, keyBytes, keyBytes.Length);
                if (rc != 0) return "sqlite3_rekey(KEY) rc=" + rc + ": " + Utf8(sqlite3_errmsg(db));
            }
            else if (mode == "verify_plain")
            {
                string integrityErr = CheckIntegrity(db);
                if (integrityErr != null) return integrityErr;
            }
            else
            {
                return "unknown convert mode: " + mode;
            }
            return null;
        }
        finally
        {
            if (db != IntPtr.Zero) sqlite3_close_v2(db);
        }
    }

    public static string Convert(string dbPath, string key, string mode)
    {
        string err = RunConvertStep(dbPath, key, mode);
        if (err == null && mode == "decrypt") err = RunConvertStep(dbPath, key, "verify_plain");
        if (err == null && mode == "encrypt") err = RunConvertStep(dbPath, key, "verify");
        return "{\"ok\":" + (err == null ? "true" : "false")
            + ",\"error\":" + (err == null ? "null" : Esc(err))
            + ",\"results\":[]}";
    }
}
"""

_CSHARP_EXE_MAIN = r"""
internal sealed class ItpeasyJsonParser
{
    private readonly string _s;
    private int _i;

    private ItpeasyJsonParser(string s)
    {
        _s = s ?? string.Empty;
        _i = (_s.Length > 0 && _s[0] == '\uFEFF') ? 1 : 0;
    }

    public static object Parse(string text)
    {
        ItpeasyJsonParser parser = new ItpeasyJsonParser(text);
        object value = parser.ParseValue();
        parser.SkipWs();
        if (parser._i != parser._s.Length)
            throw new FormatException("Trailing JSON content at offset " + parser._i);
        return value;
    }

    private void SkipWs()
    {
        while (_i < _s.Length)
        {
            char c = _s[_i];
            if (c == ' ' || c == '\t' || c == '\r' || c == '\n') _i++;
            else break;
        }
    }

    private object ParseValue()
    {
        SkipWs();
        if (_i >= _s.Length) throw new FormatException("Unexpected end of JSON");
        char c = _s[_i];
        if (c == '{') return ParseObject();
        if (c == '[') return ParseArray();
        if (c == '"') return ParseString();
        if (c == 't') { ExpectLiteral("true"); return true; }
        if (c == 'f') { ExpectLiteral("false"); return false; }
        if (c == 'n') { ExpectLiteral("null"); return null; }
        if (c == '-' || (c >= '0' && c <= '9')) return ParseNumber();
        throw new FormatException("Unexpected JSON char '" + c + "' at offset " + _i);
    }

    private void ExpectLiteral(string lit)
    {
        if (_i + lit.Length > _s.Length || string.CompareOrdinal(_s, _i, lit, 0, lit.Length) != 0)
            throw new FormatException("Expected '" + lit + "' at offset " + _i);
        _i += lit.Length;
    }

    private Dictionary<string, object> ParseObject()
    {
        _i++; // '{'
        Dictionary<string, object> dict = new Dictionary<string, object>(StringComparer.Ordinal);
        SkipWs();
        if (_i < _s.Length && _s[_i] == '}') { _i++; return dict; }
        while (true)
        {
            SkipWs();
            if (_i >= _s.Length || _s[_i] != '"')
                throw new FormatException("Expected object key string at offset " + _i);
            string key = ParseString();
            SkipWs();
            if (_i >= _s.Length || _s[_i] != ':')
                throw new FormatException("Expected ':' after object key at offset " + _i);
            _i++;
            object val = ParseValue();
            dict[key] = val;
            SkipWs();
            if (_i < _s.Length && _s[_i] == ',') { _i++; continue; }
            if (_i < _s.Length && _s[_i] == '}') { _i++; return dict; }
            throw new FormatException("Expected ',' or '}' in object at offset " + _i);
        }
    }

    private List<object> ParseArray()
    {
        _i++; // '['
        List<object> list = new List<object>();
        SkipWs();
        if (_i < _s.Length && _s[_i] == ']') { _i++; return list; }
        while (true)
        {
            list.Add(ParseValue());
            SkipWs();
            if (_i < _s.Length && _s[_i] == ',') { _i++; continue; }
            if (_i < _s.Length && _s[_i] == ']') { _i++; return list; }
            throw new FormatException("Expected ',' or ']' in array at offset " + _i);
        }
    }

    private string ParseString()
    {
        _i++; // '"'
        StringBuilder sb = new StringBuilder();
        while (_i < _s.Length)
        {
            char c = _s[_i++];
            if (c == '"') return sb.ToString();
            if (c == '\\')
            {
                if (_i >= _s.Length) throw new FormatException("Unterminated escape sequence");
                char esc = _s[_i++];
                switch (esc)
                {
                    case '"': sb.Append('"'); break;
                    case '\\': sb.Append('\\'); break;
                    case '/': sb.Append('/'); break;
                    case 'b': sb.Append('\b'); break;
                    case 'f': sb.Append('\f'); break;
                    case 'n': sb.Append('\n'); break;
                    case 'r': sb.Append('\r'); break;
                    case 't': sb.Append('\t'); break;
                    case 'u':
                        if (_i + 4 > _s.Length) throw new FormatException("Short \\u escape");
                        int code = int.Parse(
                            _s.Substring(_i, 4),
                            System.Globalization.NumberStyles.HexNumber,
                            System.Globalization.CultureInfo.InvariantCulture
                        );
                        sb.Append((char)code);
                        _i += 4;
                        break;
                    default:
                        throw new FormatException("Invalid escape '\\" + esc + "'");
                }
            }
            else
            {
                sb.Append(c);
            }
        }
        throw new FormatException("Unterminated JSON string");
    }

    private object ParseNumber()
    {
        int start = _i;
        bool isFloat = false;
        if (_s[_i] == '-') _i++;
        while (_i < _s.Length && _s[_i] >= '0' && _s[_i] <= '9') _i++;
        if (_i < _s.Length && _s[_i] == '.')
        {
            isFloat = true;
            _i++;
            while (_i < _s.Length && _s[_i] >= '0' && _s[_i] <= '9') _i++;
        }
        if (_i < _s.Length && (_s[_i] == 'e' || _s[_i] == 'E'))
        {
            isFloat = true;
            _i++;
            if (_i < _s.Length && (_s[_i] == '+' || _s[_i] == '-')) _i++;
            while (_i < _s.Length && _s[_i] >= '0' && _s[_i] <= '9') _i++;
        }
        string slice = _s.Substring(start, _i - start);
        if (isFloat)
            return double.Parse(slice, System.Globalization.CultureInfo.InvariantCulture);
        return long.Parse(slice, System.Globalization.CultureInfo.InvariantCulture);
    }
}

public static class ItpeasyBridgeMain
{
    private static void WriteResponse(string responsePath, string json)
    {
        System.IO.File.WriteAllText(responsePath, json, new UTF8Encoding(false));
    }

    private static string GetString(Dictionary<string, object> obj, string key, string fallback)
    {
        object val;
        if (!obj.TryGetValue(key, out val) || val == null) return fallback;
        return Convert.ToString(val, System.Globalization.CultureInfo.InvariantCulture);
    }

    private static bool GetBool(Dictionary<string, object> obj, string key, bool fallback)
    {
        object val;
        if (!obj.TryGetValue(key, out val) || val == null) return fallback;
        if (val is bool) return (bool)val;
        return Convert.ToBoolean(val, System.Globalization.CultureInfo.InvariantCulture);
    }

    private static int GetInt(Dictionary<string, object> obj, string key, int fallback)
    {
        object val;
        if (!obj.TryGetValue(key, out val) || val == null) return fallback;
        return Convert.ToInt32(val, System.Globalization.CultureInfo.InvariantCulture);
    }

    private static string[] GetStringArray(Dictionary<string, object> obj, string key)
    {
        object val;
        if (!obj.TryGetValue(key, out val) || val == null) return new string[0];
        List<object> list = val as List<object>;
        if (list == null) return new string[0];
        string[] items = new string[list.Count];
        for (int i = 0; i < list.Count; i++)
        {
            items[i] = list[i] == null
                ? string.Empty
                : Convert.ToString(list[i], System.Globalization.CultureInfo.InvariantCulture);
        }
        return items;
    }

    private static string _lastVendorDir = null;

    private static string ProcessRequestJson(string raw)
    {
        try
        {
            Dictionary<string, object> req = ItpeasyJsonParser.Parse(raw) as Dictionary<string, object>;
            if (req == null) throw new FormatException("Bridge request root must be a JSON object");

            string vendorDir = GetString(req, "vendor_dir", string.Empty);
            if (!string.Equals(_lastVendorDir, vendorDir, StringComparison.Ordinal))
            {
                if (!ItpeasyKernel32.SetDllDirectory(vendorDir))
                    throw new InvalidOperationException("SetDllDirectory failed for " + vendorDir);
                _lastVendorDir = vendorDir;
            }

            string operation = GetString(req, "operation", "exec");
            if (string.IsNullOrEmpty(operation)) operation = "exec";

            string dbPath = GetString(req, "db_path", string.Empty);
            string key = GetString(req, "key", string.Empty);

            if (operation != "exec")
            {
                return ItpeasySqlite.Convert(dbPath, key, operation);
            }
            string[] statements = GetStringArray(req, "statements");
            bool continueOnError = GetBool(req, "continue_on_error", false);
            int openFlags = GetInt(req, "open_flags", 1);
            return ItpeasySqlite.Execute(
                dbPath, key, openFlags, statements, continueOnError
            );
        }
        catch (Exception ex)
        {
            return "{\"ok\":false,\"error\":" + ItpeasySqlite.Esc(ex.ToString()) + ",\"results\":[]}";
        }
    }

    public static int Main(string[] args)
    {
        if (args != null && args.Length >= 1 && args[0] == "--worker")
        {
            UTF8Encoding utf8 = new UTF8Encoding(false);
            using (System.IO.StreamReader reader = new System.IO.StreamReader(Console.OpenStandardInput(), utf8))
            using (System.IO.StreamWriter writer = new System.IO.StreamWriter(Console.OpenStandardOutput(), utf8))
            {
                writer.NewLine = "\n";
                string line;
                while ((line = reader.ReadLine()) != null)
                {
                    if (line.Length == 0) continue;
                    writer.WriteLine(ProcessRequestJson(line));
                    writer.Flush();
                }
            }
            return 0;
        }

        if (args == null || args.Length < 2) return 2;
        string requestPath = args[0];
        string responsePath = args[1];
        try
        {
            string raw = System.IO.File.ReadAllText(requestPath, Encoding.UTF8);
            WriteResponse(responsePath, ProcessRequestJson(raw));
            return 0;
        }
        catch (Exception ex)
        {
            WriteResponse(
                responsePath,
                "{\"ok\":false,\"error\":" + ItpeasySqlite.Esc(ex.ToString()) + ",\"results\":[]}"
            );
            return 0;
        }
    }
}
"""

_BRIDGE_EXE_CSHARP = _CSHARP_CORE_SOURCE + "\n" + _CSHARP_EXE_MAIN

_POWERSHELL_TEMPLATE = r"""
param(
    [Parameter(Mandatory = $true)][string]$RequestPath,
    [Parameter(Mandatory = $true)][string]$ResponsePath,
    [string]$AssemblyPath = ''
)

$ErrorActionPreference = 'Stop'

function Write-Response([string]$json) {
    [IO.File]::WriteAllText($ResponsePath, $json, (New-Object Text.UTF8Encoding($false)))
}

$csharp = @'
__CSHARP_CORE__
'@

try {
    $request = Get-Content -Raw -Encoding UTF8 $RequestPath | ConvertFrom-Json

    $loaded = $false
    if ($AssemblyPath) {
        if (Test-Path -LiteralPath $AssemblyPath) {
            try {
                Add-Type -Path $AssemblyPath
                $loaded = $true
            } catch {
                $loaded = $false
                Remove-Item -LiteralPath $AssemblyPath -Force -ErrorAction SilentlyContinue
            }
        }
        if (-not $loaded) {
            try {
                $cacheDir = Split-Path -Parent $AssemblyPath
                if ($cacheDir -and -not (Test-Path -LiteralPath $cacheDir)) {
                    [IO.Directory]::CreateDirectory($cacheDir) | Out-Null
                }
                $tmpDll = Join-Path $cacheDir (".tmp_" + [Guid]::NewGuid().ToString("N") + ".dll")
                Add-Type -TypeDefinition $csharp -Language CSharp -OutputAssembly $tmpDll
                try {
                    if (-not (Test-Path -LiteralPath $AssemblyPath)) {
                        [IO.File]::Move($tmpDll, $AssemblyPath)
                    } else {
                        Remove-Item -LiteralPath $tmpDll -Force -ErrorAction SilentlyContinue
                    }
                } catch {
                    Remove-Item -LiteralPath $tmpDll -Force -ErrorAction SilentlyContinue
                }
                if (Test-Path -LiteralPath $AssemblyPath) {
                    Add-Type -Path $AssemblyPath
                    $loaded = $true
                }
            } catch {
                $loaded = $false
            }
        }
    }
    if (-not $loaded) {
        Add-Type -TypeDefinition $csharp -Language CSharp
    }

    $vendorDir = [string]$request.vendor_dir
    if (-not [ItpeasyKernel32]::SetDllDirectory($vendorDir)) {
        throw "SetDllDirectory failed for $vendorDir"
    }

    $operation = 'exec'
    if ($request.PSObject.Properties.Name -contains 'operation' -and $request.operation) {
        $operation = [string]$request.operation
    }

    if ($operation -ne 'exec') {
        $responseJson = [ItpeasySqlite]::Convert(
            [string]$request.db_path,
            [string]$request.key,
            $operation
        )
        Write-Response $responseJson
    } else {
        $statements = @($request.statements | ForEach-Object { [string]$_ })
        $continueOnError = $false
        if ($request.PSObject.Properties.Name -contains 'continue_on_error') {
            $continueOnError = [bool]$request.continue_on_error
        }
        $openFlags = 1
        if ($request.PSObject.Properties.Name -contains 'open_flags') {
            $openFlags = [int]$request.open_flags
        }

        $responseJson = [ItpeasySqlite]::Execute(
            [string]$request.db_path,
            [string]$request.key,
            $openFlags,
            $statements,
            $continueOnError
        )
        Write-Response $responseJson
    }
}
catch {
    $message = $_.Exception.ToString()
    Write-Response ('{"ok":false,"error":' + (ConvertTo-Json $message -Compress) + ',"results":[]}')
}
"""

_POWERSHELL_SCRIPT = _POWERSHELL_TEMPLATE.replace("__CSHARP_CORE__", _CSHARP_CORE_SOURCE.rstrip())

_COMPILE_LOCK = threading.Lock()
_DISABLED_EXE_KEYS: set[tuple[str, str]] = set()
_WORKER_POOL_LOCK = threading.Lock()
_WORKER_POOL: dict[tuple[str, str], _PersistentBridgeWorker] = {}

#: Human-readable transport tiers, ordered from fastest to slowest.  Measured
#: on a 6.4 MiB project: Tier 0 ~0.6 ms, Tier 1 ~69 ms, Tier 2 ~1.2 s per query.
BRIDGE_TIER_LABELS: dict[str, str] = {
    "tier0_worker": "Tier 0: persistent 32-bit worker",
    "tier1_exe": "Tier 1: one-shot cached 32-bit EXE",
    "tier2_powershell": "Tier 2: PowerShell + cached DLL",
    "tier3_powershell": "Tier 3: in-memory PowerShell fallback",
}
_DEGRADED_TIERS = frozenset({"tier1_exe", "tier2_powershell", "tier3_powershell"})
_TRANSPORT_LOCK = threading.Lock()
_LAST_TIER: str | None = None
_TIER_COUNTS: dict[str, int] = {}
_LAST_WARNED_TIER: str | None = None


def _record_bridge_tier(tier: str) -> None:
    """Record the transport tier used for the latest request.

    Degraded tiers emit a one-time stderr warning (per tier transition) so a
    field MCP log shows the 100x/1900x slowdown instead of silently waiting.
    """

    global _LAST_TIER, _LAST_WARNED_TIER
    with _TRANSPORT_LOCK:
        _LAST_TIER = tier
        _TIER_COUNTS[tier] = _TIER_COUNTS.get(tier, 0) + 1
        should_warn = tier in _DEGRADED_TIERS and tier != _LAST_WARNED_TIER
        if should_warn:
            _LAST_WARNED_TIER = tier
    if should_warn:
        label = BRIDGE_TIER_LABELS.get(tier, tier)
        sys.stderr.write(
            "[itpeasy-bridge] WARNING: native SQLite transport degraded to "
            f"{label} ({tier}); each query is ~100-1900x slower than Tier 0. "
            "Check the cached bridge EXE / AppLocker and do not pass "
            "use_worker=False.\n"
        )
        sys.stderr.flush()


def get_bridge_transport_status() -> dict[str, Any]:
    """Return the last transport tier and per-tier request counts for this process."""

    with _TRANSPORT_LOCK:
        last_tier = _LAST_TIER
        counts = dict(_TIER_COUNTS)
    return {
        "last_tier": last_tier,
        "last_tier_label": BRIDGE_TIER_LABELS.get(last_tier or "", None),
        "tier_counts": dict(sorted(counts.items())),
        "degraded": bool(last_tier in _DEGRADED_TIERS),
        "tier_labels": dict(BRIDGE_TIER_LABELS),
    }


class _PersistentBridgeWorker:
    """Long-lived 32-bit x86 ``--worker`` process communicating via JSONL stdio."""

    def __init__(self, exe_path: Path) -> None:
        self.exe_path = exe_path
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None

    def _start_locked(self) -> subprocess.Popen[bytes]:
        proc = subprocess.Popen(
            [str(self.exe_path), "--worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_creationflags(),
        )
        self._proc = proc
        return proc

    def _close_locked(self, *, force: bool = False) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        try:
            if force:
                proc.kill()
                proc.wait(timeout=2.0)
            else:
                proc.wait(timeout=1.0)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def close(self) -> None:
        with self._lock:
            self._close_locked(force=False)

    def send(
        self,
        request: dict[str, Any],
        *,
        timeout_s: float,
    ) -> tuple[bool, dict[str, Any] | None]:
        payload = (
            json.dumps(request, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode("utf-8")

        with self._lock:
            try:
                proc = self._proc
                if proc is None or proc.poll() is not None:
                    self._close_locked(force=True)
                    proc = self._start_locked()
            except OSError:
                self._close_locked(force=True)
                return False, None

            assert proc.stdin is not None and proc.stdout is not None
            timed_out = False

            def _kill_on_timeout() -> None:
                nonlocal timed_out
                timed_out = True
                try:
                    proc.kill()
                except OSError:
                    pass

            timer = threading.Timer(float(timeout_s), _kill_on_timeout)
            timer.daemon = True
            timer.start()
            try:
                proc.stdin.write(payload)
                proc.stdin.flush()
                raw_line = proc.stdout.readline()
            except OSError:
                raw_line = b""
            finally:
                timer.cancel()

            if timed_out:
                self._close_locked(force=True)
                raise subprocess.TimeoutExpired(
                    cmd=[str(self.exe_path), "--worker"],
                    timeout=timeout_s,
                )

            if not raw_line:
                self._close_locked(force=True)
                return False, None

            try:
                parsed = json.loads(raw_line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._close_locked(force=True)
                return False, None

            if not isinstance(parsed, dict):
                self._close_locked(force=True)
                return False, None
            return True, parsed


def _get_worker(exe_path: Path, vendor_dir: str) -> _PersistentBridgeWorker:
    key = (
        os.path.normcase(os.path.normpath(str(exe_path))),
        os.path.normcase(os.path.normpath(str(vendor_dir))),
    )
    with _WORKER_POOL_LOCK:
        worker = _WORKER_POOL.get(key)
        if worker is None:
            worker = _PersistentBridgeWorker(exe_path)
            _WORKER_POOL[key] = worker
        return worker


def shutdown_bridge_workers() -> None:
    """Cleanly terminate all pooled 32-bit SQLite bridge worker processes."""
    with _WORKER_POOL_LOCK:
        workers = list(_WORKER_POOL.values())
        _WORKER_POOL.clear()
    for worker in workers:
        worker.close()


atexit.register(shutdown_bridge_workers)


def core_csharp_hash(source: str = _CSHARP_CORE_SOURCE) -> str:
    """Return the short content hash for the cached PowerShell DLL assembly."""
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def exe_csharp_hash(source: str = _BRIDGE_EXE_CSHARP) -> str:
    """Return the short content hash for the cached 32-bit x86 helper EXE."""
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def resolve_cache_dir(cache_dir: Path | None = None) -> Path:
    """Return the directory used to store compiled SQLite bridge artifacts."""
    return Path(cache_dir) if cache_dir is not None else get_cache_dir()


def cached_dll_path(cache_dir: Path | None = None) -> Path:
    """Return the deterministic cached DLL path for PowerShell ``Add-Type -Path``."""
    return resolve_cache_dir(cache_dir) / f"sqlite_bridge_lib_{core_csharp_hash()}.dll"


def cached_exe_path(cache_dir: Path | None = None) -> Path:
    """Return the deterministic cached 32-bit x86 helper EXE path."""
    return resolve_cache_dir(cache_dir) / f"sqlite_bridge_x86_{exe_csharp_hash()}.exe"


def resolve_csc32(explicit: Path | None = None) -> Path | None:
    """Locate the .NET Framework ``csc.exe`` compiler capable of ``/platform:x86``."""
    if os.name != "nt":
        return None
    if explicit is not None:
        candidate = Path(explicit)
        return candidate if candidate.is_file() else None
    system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    for subdir in ("Framework", "Framework64"):
        candidate = system_root / "Microsoft.NET" / subdir / "v4.0.30319" / "csc.exe"
        if candidate.is_file():
            return candidate
    return None


def _creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _unlink_quiet(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def ensure_cached_exe(
    *,
    cache_dir: Path | None = None,
    csc_path: Path | None = None,
    timeout_s: float = 60.0,
    force_rebuild: bool = False,
) -> tuple[Path | None, bool]:
    """Ensure the cached 32-bit x86 bridge EXE exists.

    Returns ``(exe_path, freshly_built)``.  Returns ``(None, False)`` if
    compilation is unavailable or fails so callers can fall back to PowerShell.
    """
    target = cached_exe_path(cache_dir)
    if not force_rebuild and target.is_file() and target.stat().st_size > 0:
        return target, False

    csc = resolve_csc32(csc_path)
    if csc is None:
        return None, False

    with _COMPILE_LOCK:
        if not force_rebuild and target.is_file() and target.stat().st_size > 0:
            return target, False
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return None, False

        token = f"{os.getpid()}_{uuid.uuid4().hex[:8]}"
        tmp_cs = target.parent / f".tmp_bridge_{token}.cs"
        tmp_exe = target.parent / f".tmp_bridge_{token}.exe"
        try:
            tmp_cs.write_text(_BRIDGE_EXE_CSHARP, encoding="utf-8")
            completed = subprocess.run(
                [
                    str(csc),
                    "/nologo",
                    "/target:exe",
                    "/platform:x86",
                    "/optimize+",
                    f"/out:{tmp_exe}",
                    str(tmp_cs),
                ],
                capture_output=True,
                timeout=max(10.0, min(float(timeout_s), 60.0)),
                creationflags=_creationflags(),
            )
            if completed.returncode != 0 or not tmp_exe.is_file():
                return None, False

            try:
                os.replace(tmp_exe, target)
            except OSError:
                # Another concurrent process may hold/have published target.
                if target.is_file() and target.stat().st_size > 0:
                    return target, False
                return None, False
            return target, True
        except (OSError, subprocess.TimeoutExpired):
            return None, False
        finally:
            _unlink_quiet(tmp_cs)
            _unlink_quiet(tmp_exe)


def _run_exe_once(
    exe_path: Path,
    request_path: Path,
    response_path: Path,
    *,
    timeout_s: float,
) -> tuple[bool, dict[str, Any] | None]:
    """Invoke cached EXE once.  Returns ``(ok_transport, parsed_json)``.

    Raises ``subprocess.TimeoutExpired`` unchanged; returns ``(False, None)``
    on process launch errors or missing/corrupt response so caller may heal or
    fall back to PowerShell.
    """
    _unlink_quiet(response_path)
    try:
        completed = subprocess.run(
            [str(exe_path), str(request_path), str(response_path)],
            capture_output=True,
            timeout=timeout_s,
            creationflags=_creationflags(),
        )
    except OSError:
        return False, None

    if not response_path.is_file():
        return False, None
    try:
        parsed = json.loads(response_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, None
    if completed.returncode != 0 and not isinstance(parsed, dict):
        return False, None
    return True, parsed


def _run_powershell_bridge(
    *,
    powershell_path: Path,
    work_dir: Path,
    request_path: Path,
    response_path: Path,
    assembly_path: Path | None,
    timeout_s: float,
) -> tuple[subprocess.CompletedProcess[bytes], Path]:
    script_path = work_dir / "bridge.ps1"
    script_path.write_text(_POWERSHELL_SCRIPT, encoding="utf-8")
    command = [
        str(powershell_path),
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script_path),
        "-RequestPath",
        str(request_path),
        "-ResponsePath",
        str(response_path),
    ]
    if assembly_path is not None:
        command.extend(["-AssemblyPath", str(assembly_path)])
    completed = subprocess.run(
        command,
        capture_output=True,
        timeout=timeout_s,
        creationflags=_creationflags(),
    )
    return completed, response_path


def run_native_bridge(
    *,
    request: dict[str, Any],
    powershell_path: Path,
    timeout_s: float,
    cache_dir: Path | None = None,
    prefer_exe: bool = True,
    use_worker: bool | None = None,
    csc_path: Path | None = None,
) -> dict[str, Any]:
    """Execute one SQLite bridge request via cached x86 worker/EXE or PowerShell fallback.

    Raises ``subprocess.TimeoutExpired`` on timeout and ``ValueError`` /
    ``RuntimeError`` with descriptive messages on transport failures.
    """
    resolved_cache = resolve_cache_dir(cache_dir)
    cache_key = (os.path.normcase(os.path.normpath(str(resolved_cache))), exe_csharp_hash())
    # Tier 0 stays enabled for an explicit ``cache_dir``; only an explicit
    # ``use_worker=False`` (or ``prefer_exe=False``) opts out.  Passing the
    # default cache path used to disable the persistent worker silently and
    # turn every query from ~0.6 ms into ~69 ms/1.2 s.
    worker_enabled = True if use_worker is None else bool(use_worker)

    # Tier 0: long-lived 32-bit x86 stdio worker (zero CreateProcess / temp dir).
    if prefer_exe and worker_enabled and cache_key not in _DISABLED_EXE_KEYS:
        exe_path, _fresh = ensure_cached_exe(
            cache_dir=resolved_cache,
            csc_path=csc_path,
            timeout_s=timeout_s,
        )
        if exe_path is not None:
            worker = _get_worker(exe_path, str(request.get("vendor_dir") or ""))
            ok, parsed = worker.send(request, timeout_s=timeout_s)
            if ok and parsed is not None:
                _record_bridge_tier("tier0_worker")
                return parsed
            # Worker exited unexpectedly (e.g. crashed or stale handle): retry once
            # with a fresh worker before falling back to one-shot EXE / PowerShell.
            ok_retry, parsed_retry = worker.send(request, timeout_s=timeout_s)
            if ok_retry and parsed_retry is not None:
                _record_bridge_tier("tier0_worker")
                return parsed_retry

    with tempfile.TemporaryDirectory(prefix="itpeasy_hmiproj_") as tmp:
        work = Path(tmp)
        request_path = work / "request.json"
        response_path = work / "response.json"
        request_path.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")

        # Tier 1: one-shot cached 32-bit x86 helper executable (also self-heals corrupt cache).
        if prefer_exe and cache_key not in _DISABLED_EXE_KEYS:
            exe_path, freshly_built = ensure_cached_exe(
                cache_dir=resolved_cache,
                csc_path=csc_path,
                timeout_s=timeout_s,
            )
            if exe_path is not None:
                ok, parsed = _run_exe_once(
                    exe_path, request_path, response_path, timeout_s=timeout_s
                )
                if ok and parsed is not None:
                    _record_bridge_tier("tier1_exe")
                    return parsed

                # If a previously cached binary failed (e.g. truncated/corrupt),
                # rebuild once and retry before disabling Tier 1 for this cache key.
                if not freshly_built:
                    shutdown_bridge_workers()
                    _unlink_quiet(exe_path)
                    rebuilt_path, _ = ensure_cached_exe(
                        cache_dir=resolved_cache,
                        csc_path=csc_path,
                        timeout_s=timeout_s,
                        force_rebuild=True,
                    )
                    if rebuilt_path is not None:
                        ok2, parsed2 = _run_exe_once(
                            rebuilt_path, request_path, response_path, timeout_s=timeout_s
                        )
                        if ok2 and parsed2 is not None:
                            _record_bridge_tier("tier1_exe")
                            return parsed2

                # Persistent execution failure (e.g. AppLocker) -> fall back to Tier 2.
                _DISABLED_EXE_KEYS.add(cache_key)
            else:
                _DISABLED_EXE_KEYS.add(cache_key)

        # Tier 2 / Tier 3: 32-bit PowerShell with cached DLL (and in-memory fallback).
        _unlink_quiet(response_path)
        completed, _ = _run_powershell_bridge(
            powershell_path=powershell_path,
            work_dir=work,
            request_path=request_path,
            response_path=response_path,
            assembly_path=cached_dll_path(resolved_cache),
            timeout_s=timeout_s,
        )
        if not response_path.is_file():
            stderr = completed.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(
                f"native sqlite bridge produced no response (exit {completed.returncode}): {stderr[:800]}"
            )
        try:
            response = json.loads(response_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"native sqlite bridge returned invalid JSON: {exc}") from exc
        try:
            dll_cached = cached_dll_path(resolved_cache).is_file()
        except OSError:
            dll_cached = False
        _record_bridge_tier("tier2_powershell" if dll_cached else "tier3_powershell")
        return response


def reset_bridge_cache_state() -> None:
    """Clear in-process Tier-1 disable flags, worker pool, and tier counters."""
    global _LAST_TIER, _LAST_WARNED_TIER
    shutdown_bridge_workers()
    _DISABLED_EXE_KEYS.clear()
    with _TRANSPORT_LOCK:
        _LAST_TIER = None
        _LAST_WARNED_TIER = None
        _TIER_COUNTS.clear()


__all__ = [
    "_BRIDGE_EXE_CSHARP",
    "_CSHARP_CORE_SOURCE",
    "_POWERSHELL_SCRIPT",
    "BRIDGE_TIER_LABELS",
    "cached_dll_path",
    "cached_exe_path",
    "core_csharp_hash",
    "ensure_cached_exe",
    "exe_csharp_hash",
    "get_bridge_transport_status",
    "reset_bridge_cache_state",
    "resolve_cache_dir",
    "resolve_csc32",
    "run_native_bridge",
    "shutdown_bridge_workers",
]
