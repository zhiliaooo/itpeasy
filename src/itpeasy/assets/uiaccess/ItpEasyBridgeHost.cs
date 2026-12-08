using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Threading;

internal static class Program
{
    private static Mutex _singleInstanceMutex;

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool SetDllDirectoryW(string lpPathName);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr LoadLibraryW(string lpLibFileName);

    [DllImport("kernel32.dll", CharSet = CharSet.Ansi, SetLastError = true)]
    private static extern IntPtr GetProcAddress(IntPtr hModule, string procName);

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate int PyMainDelegate(
        int argc,
        [MarshalAs(UnmanagedType.LPArray, ArraySubType = UnmanagedType.LPWStr)] string[] argv
    );

    private static string DefaultDataDir()
    {
        string envData = Environment.GetEnvironmentVariable("ITP_DATA_DIR");
        if (!string.IsNullOrEmpty(envData))
        {
            return envData;
        }
        string localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        if (!string.IsNullOrEmpty(localAppData))
        {
            return Path.Combine(localAppData, "itpeasy");
        }
        return Path.Combine(Path.GetTempPath(), "itpeasy");
    }

    private static void LogError(string logFile, string message)
    {
        try
        {
            string target = string.IsNullOrEmpty(logFile)
                ? Path.Combine(DefaultDataDir(), "logs", "uiaccess_host.log")
                : logFile;
            string dir = Path.GetDirectoryName(target);
            if (!string.IsNullOrEmpty(dir))
            {
                Directory.CreateDirectory(dir);
            }
            File.AppendAllText(target, "[" + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "] " + message + Environment.NewLine);
        }
        catch
        {
        }
    }

    private static Dictionary<string, string> ReadConfig(string cfgPath)
    {
        var map = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (string rawLine in File.ReadAllLines(cfgPath))
        {
            string line = rawLine.Trim();
            if (line.Length == 0 || line.StartsWith("#"))
            {
                continue;
            }
            int eq = line.IndexOf('=');
            if (eq <= 0)
            {
                continue;
            }
            map[line.Substring(0, eq).Trim()] = line.Substring(eq + 1).Trim();
        }
        return map;
    }

    private static string GetValue(Dictionary<string, string> cfg, params string[] keys)
    {
        foreach (string key in keys)
        {
            string val;
            if (cfg.TryGetValue(key, out val) && !string.IsNullOrEmpty(val))
            {
                return val;
            }
        }
        return "";
    }

    [STAThread]
    private static int Main(string[] args)
    {
        bool createdNew;
        _singleInstanceMutex = new Mutex(
            true,
            @"Local\itpeasy-bridge-uiaccess-singleton",
            out createdNew
        );
        if (!createdNew)
        {
            return 0;
        }

        string exePath = Assembly.GetExecutingAssembly().Location;
        string exeDir = Path.GetDirectoryName(exePath) ?? ".";
        string cfgPath = Path.Combine(exeDir, "bridge_host.cfg");
        string logFile = "";

        try
        {
            if (!File.Exists(cfgPath))
            {
                LogError("", "Missing bridge_host.cfg at: " + cfgPath);
                return 2;
            }
            var cfg = ReadConfig(cfgPath);
            logFile = GetValue(cfg, "log_file");
            if (string.IsNullOrEmpty(logFile))
            {
                logFile = Path.Combine(DefaultDataDir(), "logs", "bridge.log");
            }

            string pythonHome = GetValue(cfg, "python_home", "python_dir");
            string pythonDll = GetValue(cfg, "python_dll");
            string pythonPath = GetValue(cfg, "python_path");
            string entryMode = GetValue(cfg, "entry_mode");
            string repoRoot = GetValue(cfg, "repo_root");
            string workDir = GetValue(cfg, "work_dir");

            if (string.IsNullOrEmpty(pythonHome) || string.IsNullOrEmpty(pythonDll))
            {
                LogError(logFile, "bridge_host.cfg missing python_home/python_dir or python_dll.");
                return 3;
            }

            if (string.IsNullOrEmpty(entryMode))
            {
                entryMode = string.IsNullOrEmpty(repoRoot) ? "module" : "script";
            }

            var argv = new List<string> { exePath };
            if (string.Equals(entryMode, "module", StringComparison.OrdinalIgnoreCase))
            {
                argv.Add("-m");
                argv.Add("itpeasy");
                argv.Add("bridge");
            }
            else if (string.Equals(entryMode, "script", StringComparison.OrdinalIgnoreCase))
            {
                if (string.IsNullOrEmpty(repoRoot))
                {
                    LogError(logFile, "bridge_host.cfg entry_mode=script requires repo_root.");
                    return 3;
                }
                string itpPy = Path.Combine(repoRoot, "itp.py");
                if (!File.Exists(itpPy))
                {
                    LogError(logFile, "Missing itp.py at: " + itpPy);
                    return 4;
                }
                argv.Add(itpPy);
                argv.Add("bridge");
            }
            else
            {
                LogError(logFile, "Unsupported entry_mode in bridge_host.cfg: " + entryMode);
                return 3;
            }

            Environment.SetEnvironmentVariable("PYTHONHOME", pythonHome);
            Environment.SetEnvironmentVariable("PYTHONUTF8", "1");
            if (!string.IsNullOrEmpty(pythonPath))
            {
                string existingPyPath = Environment.GetEnvironmentVariable("PYTHONPATH");
                Environment.SetEnvironmentVariable(
                    "PYTHONPATH",
                    string.IsNullOrEmpty(existingPyPath) ? pythonPath : (pythonPath + ";" + existingPyPath)
                );
            }

            if (string.IsNullOrEmpty(workDir))
            {
                workDir = !string.IsNullOrEmpty(repoRoot) ? repoRoot : DefaultDataDir();
            }
            try
            {
                Directory.CreateDirectory(workDir);
                Environment.CurrentDirectory = workDir;
            }
            catch
            {
                Environment.CurrentDirectory = exeDir;
            }

            SetDllDirectoryW(pythonHome);
            IntPtr hPy = LoadLibraryW(pythonDll);
            if (hPy == IntPtr.Zero)
            {
                LogError(logFile, "LoadLibraryW failed for " + pythonDll + " WinError=" + Marshal.GetLastWin32Error());
                return 5;
            }

            IntPtr pPyMain = GetProcAddress(hPy, "Py_Main");
            if (pPyMain == IntPtr.Zero)
            {
                LogError(logFile, "GetProcAddress(Py_Main) failed WinError=" + Marshal.GetLastWin32Error());
                return 6;
            }

            var pyMain = (PyMainDelegate)Marshal.GetDelegateForFunctionPointer(pPyMain, typeof(PyMainDelegate));
            bool hasLogFlag = false;
            foreach (string a in args)
            {
                if (string.Equals(a, "--log-file", StringComparison.OrdinalIgnoreCase))
                {
                    hasLogFlag = true;
                }
                argv.Add(a);
            }
            if (!hasLogFlag && !string.IsNullOrEmpty(logFile))
            {
                argv.Add("--log-file");
                argv.Add(logFile);
            }

            return pyMain(argv.Count, argv.ToArray());
        }
        catch (Exception ex)
        {
            LogError(logFile, "Unhandled host error: " + ex);
            return 1;
        }
    }
}
