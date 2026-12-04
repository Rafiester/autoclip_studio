using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

[assembly: AssemblyTitle("AutoClip Studio")]
[assembly: AssemblyProduct("AutoClip Studio")]
[assembly: AssemblyDescription("AutoClip Studio source launcher")]
[assembly: AssemblyVersion("1.0.0.0")]

internal static class Launcher
{
    private const string Title = "AutoClip Studio";
    private const string AppUserModelId = "AutoClip.Studio";

    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    private static extern int SetCurrentProcessExplicitAppUserModelID(string appId);
    private static readonly string Root = ResolveCheckoutRoot();
    private static readonly string SetupScript = Path.Combine(Root, "scripts", "setup.py");
    private static readonly string LogPath = Path.Combine(DataRoot(), "logs", "launcher.log");

    private static string ResolveCheckoutRoot()
    {
        string configured = Environment.GetEnvironmentVariable("AUTOCLIP_ROOT");
        if (!string.IsNullOrWhiteSpace(configured))
        {
            string full = Path.GetFullPath(configured.Trim());
            if (IsCheckoutDir(full)) return full;
        }
        string baseDir = Path.GetFullPath(AppDomain.CurrentDomain.BaseDirectory);
        DirectoryInfo current = new DirectoryInfo(baseDir);
        for (int depth = 0; depth < 5 && current != null; depth++)
        {
            if (IsCheckoutDir(current.FullName)) return current.FullName;
            current = current.Parent;
        }
        return baseDir;
    }

    private static bool IsCheckoutDir(string candidate)
    {
        return !string.IsNullOrEmpty(candidate)
            && File.Exists(Path.Combine(candidate, "main.py"))
            && File.Exists(Path.Combine(candidate, "scripts", "setup.py"));
    }

    private static string ResolveRuntimeRoot()
    {
        string configured = Environment.GetEnvironmentVariable("AUTOCLIP_RUNTIME_DIR");
        if (!string.IsNullOrWhiteSpace(configured))
            return Path.GetFullPath(Path.IsPathRooted(configured) ? configured : Path.Combine(Root, configured));
        if (IsCheckoutDir(Root))
            return Path.Combine(Root, "runtime");
        return Path.Combine(DataRoot(), "runtime");
    }

    private static string ResolveVenvPython(bool windowed)
    {
        string runtimeVenv = Path.Combine(ResolveRuntimeRoot(), "venv", "Scripts", windowed ? "pythonw.exe" : "python.exe");
        string legacyDir = Path.Combine(Root, ".venv");
        string legacyVenv = Path.Combine(legacyDir, "Scripts", windowed ? "pythonw.exe" : "python.exe");
        bool legacyComplete = File.Exists(Path.Combine(legacyDir, "pyvenv.cfg"))
            && File.Exists(Path.Combine(legacyDir, "Scripts", "pythonw.exe"))
            && File.Exists(legacyVenv);
        if (!File.Exists(runtimeVenv) && legacyComplete)
            return legacyVenv;
        return runtimeVenv;
    }

    private static void EnsureRuntimeDirectories(string runtimeRoot)
    {
        string[] dirs =
        {
            runtimeRoot,
            Path.Combine(runtimeRoot, "python"),
            Path.Combine(runtimeRoot, "tools"),
            Path.Combine(runtimeRoot, "models"),
            Path.Combine(runtimeRoot, "cache"),
            Path.Combine(runtimeRoot, "temp"),
            Path.Combine(runtimeRoot, "cache", "uv"),
            Path.Combine(runtimeRoot, "cache", "pycache"),
            Path.Combine(runtimeRoot, "cache", "huggingface")
        };
        foreach (string dir in dirs) Directory.CreateDirectory(dir);
    }

    private static void ApplyRuntimeEnvironment(string runtimeRoot)
    {
        string cacheRoot = Path.Combine(runtimeRoot, "cache");
        string modelsRoot = Path.Combine(runtimeRoot, "models");
        Environment.SetEnvironmentVariable("AUTOCLIP_RUNTIME_DIR", runtimeRoot);
        Environment.SetEnvironmentVariable("AUTOCLIP_TEMP_DIR", Path.Combine(runtimeRoot, "temp"));
        Environment.SetEnvironmentVariable("UV_PYTHON_INSTALL_DIR", Path.Combine(runtimeRoot, "python"));
        Environment.SetEnvironmentVariable("UV_CACHE_DIR", Path.Combine(cacheRoot, "uv"));
        Environment.SetEnvironmentVariable("PYTHONPYCACHEPREFIX", Path.Combine(cacheRoot, "pycache"));
        Environment.SetEnvironmentVariable("HF_HOME", Path.Combine(cacheRoot, "huggingface"));
        Environment.SetEnvironmentVariable("HF_HUB_CACHE", modelsRoot);
        Environment.SetEnvironmentVariable("HF_XET_CACHE", Path.Combine(cacheRoot, "huggingface", "xet"));
        Environment.SetEnvironmentVariable("TORCH_HOME", Path.Combine(modelsRoot, "torch"));
        Environment.SetEnvironmentVariable("XDG_CACHE_HOME", Path.Combine(cacheRoot, "xdg"));
        Environment.SetEnvironmentVariable("DEEPFILTERNET_CACHE", Path.Combine(modelsRoot, "deepfilternet"));
        Environment.SetEnvironmentVariable("DF_CACHE_DIR", Path.Combine(modelsRoot, "deepfilternet"));
        Environment.SetEnvironmentVariable("PYTHONIOENCODING", "utf-8");
    }

    [STAThread]
    private static int Main(string[] arguments)
    {
        SetCurrentProcessExplicitAppUserModelID(AppUserModelId);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        string option = arguments.Length == 0 ? "" : arguments[0];
        string instance = @"Local\AutoClipStudio-" + Hash(new MemoryStream(
            Encoding.UTF8.GetBytes(Root.TrimEnd('\\').ToUpperInvariant()))).Substring(0, 24);
        try
        {
            if (arguments.Length > 1 || (option != "" && option != "--check" && option != "--setup" && option != "--stop"))
                throw new ArgumentException("Supported options are --check, --setup, and --stop.");
            if (option == "--stop") return Stop(instance);
            if (option == "--check")
            {
                Directory.CreateDirectory(Path.GetDirectoryName(LogPath));
                using (var job = new WindowsJob()) return IsReady(job) ? 0 : 1;
            }
            string session;
            using (var user = WindowsIdentity.GetCurrent())
                session = @"Local\" + AppUserModelId + "." + user.User.Value;
            using (var activation = new EventWaitHandle(false, EventResetMode.AutoReset, session + ".Activate"))
            using (var primary = new Mutex(false, session + ".Instance"))
            {
                if (!WaitMutex(primary, 0))
                {
                    activation.Set();
                    return 0;
                }
                try
                {
                    // Preserve checkout-scoped --stop ownership independently of the session gate.
                    using (var checkout = new Mutex(false, instance))
                    {
                        if (!WaitMutex(checkout, 0)) return 1;
                        try
                        {
                            using (var stop = new EventWaitHandle(false, EventResetMode.ManualReset, instance + "-stop"))
                            using (var job = new WindowsJob())
                            {
                                Directory.CreateDirectory(Path.GetDirectoryName(LogPath));
                                return Launch(job, stop, activation, option);
                            }
                        }
                        finally { checkout.ReleaseMutex(); }
                    }
                }
                finally { primary.ReleaseMutex(); }
            }
        }
        catch (Exception error)
        {
            try { Log(error.ToString()); } catch (IOException) { } catch (UnauthorizedAccessException) { }
            if (option != "--check")
                MessageBox.Show(error.Message + "\n\nLauncher log: " + LogPath, Title,
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }

    private static int Launch(WindowsJob job, EventWaitHandle stop, EventWaitHandle activation, string option)
    {
        string entry = Path.Combine(Root, "main.py");
        if (!File.Exists(entry) || !File.Exists(SetupScript))
            throw new FileNotFoundException("Keep this launcher inside the AutoClip Studio source checkout or dist/windows.");
        string runtimeRoot = ResolveRuntimeRoot();
        EnsureRuntimeDirectories(runtimeRoot);
        ApplyRuntimeEnvironment(runtimeRoot);

        bool hasFullCheckout = File.Exists(Path.Combine(Root, "autoclip_studio", "gui.py"));
        string splashEventName = @"Local\AutoClipSplash-" + Guid.NewGuid().ToString("N");
        string splashStatusPath = Path.Combine(DataRoot(), "logs", "splash-status-" + Guid.NewGuid().ToString("N") + ".txt");
        SplashController splash = null;
        EventWaitHandle splashReadyEvent = null;

        try
        {
            if (option == "" && hasFullCheckout)
            {
                splashReadyEvent = new EventWaitHandle(false, EventResetMode.ManualReset, splashEventName);
                splash = new SplashController(Root, DataRoot(), splashReadyEvent, splashStatusPath);
                splash.UpdateStatus("Searching for Brain Cells...", 5);
            }

            Log("Checking the checkout runtime");
            bool ready = IsReady(job);
            if (stop.WaitOne(0)) return 0;
            if (option == "--setup" || !ready)
            {
                if (splash != null)
                {
                    splash.UpdateStatus("Opening First-Time Setup...", 10);
                    Thread.Sleep(400);
                    splash.DismissImmediate();
                }
                if (!RunSetupDialog(job, stop, activation, runtimeRoot)) return 1;
                if (stop.WaitOne(0)) return 0;
            }

            Environment.SetEnvironmentVariable("AUTOCLIP_MANAGED_LAUNCH", "1");
            Environment.SetEnvironmentVariable("AUTOCLIP_WINDOWS_INSTANCE_OWNER", "1");
            if (splash != null)
            {
                Environment.SetEnvironmentVariable("AUTOCLIP_SPLASH_EVENT", splashEventName);
                Environment.SetEnvironmentVariable("AUTOCLIP_SPLASH_STATUS", splashStatusPath);
                splash.UpdateStatus("Brewing Digital Coffee...", 10);
            }
            Log("Launching source main.py");
            using (var application = job.Start(ResolveVenvPython(true), new[] { entry }, Root, LogPath))
            {
                while (!application.Wait(100))
                {
                    if (!stop.WaitOne(0)) continue;
                    if (splash != null) splash.DismissImmediate();
                    Log("Requesting a graceful shutdown");
                    for (int attempt = 0; attempt < 30; attempt++)
                    {
                        job.RequestClose();
                        if (application.Wait(1000))
                        {
                            Log("Source process stopped");
                            return 0;
                        }
                    }
                    Log("Graceful shutdown timed out; closing the checkout job");
                    return 0;
                }
                if (splash != null) splash.DismissImmediate();
                int code = application.ExitCode();
                Log("Source process exited with code " + code);
                if (code != 0 && !stop.WaitOne(0))
                    throw new InvalidOperationException("AutoClip Studio could not start or exited unexpectedly.\n" +
                        "Application log: " + Path.Combine(DataRoot(), "logs", "autoclip.log"));
                return code;
            }
        }
        finally
        {
            if (splash != null) splash.Dispose();
            if (splashReadyEvent != null) splashReadyEvent.Dispose();
        }
    }

    private static bool IsReady(WindowsJob job)
    {
        string pythonExe = ResolveVenvPython(false);
        if (!File.Exists(pythonExe))
        {
            Log("The project-local Python environment is missing at " + pythonExe);
            return false;
        }
        try { return Run(job, pythonExe, SetupScript, "--check") == 0; }
        catch (System.ComponentModel.Win32Exception error)
        {
            Log(error.Message);
            return false;
        }
    }

    [DllImport("user32.dll")]
    private static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);

    private static bool RunSetupDialog(WindowsJob job, EventWaitHandle stop, EventWaitHandle activation, string runtimeRoot)
    {
        IntPtr previousDpiContext = IntPtr.Zero;
        bool switchedDpi = false;
        try
        {
            // Match SplashController's Per-Monitor v2 context before creating the setup window.
            previousDpiContext = SetThreadDpiAwarenessContext(new IntPtr(-4));
            switchedDpi = previousDpiContext != IntPtr.Zero;
        }
        catch (EntryPointNotFoundException) { }
        catch (MissingMethodException) { }
        try
        {
            using (var wizard = new SetupWizardForm(Root, ResolveVenvPython(false), SetupScript, runtimeRoot, job, stop, Log))
            using (var focus = new System.Windows.Forms.Timer { Interval = 120 })
            {
                focus.Tick += delegate
                {
                    if (!activation.WaitOne(0)) return;
                    if (wizard.WindowState == FormWindowState.Minimized)
                        wizard.WindowState = FormWindowState.Normal;
                    wizard.Activate();
                };
                focus.Start();
                return wizard.ShowDialog() == DialogResult.OK;
            }
        }
        finally
        {
            if (switchedDpi)
            {
                try { SetThreadDpiAwarenessContext(previousDpiContext); }
                catch (EntryPointNotFoundException) { }
                catch (MissingMethodException) { }
            }
        }
    }

    private static void Install(WindowsJob job)
    {
        string runtimeRoot = ResolveRuntimeRoot();
        EnsureRuntimeDirectories(runtimeRoot);
        string uv = EnsureUv(runtimeRoot);
        string pythonExe = ResolveVenvPython(false);
        bool supported = File.Exists(pythonExe) && Run(job, pythonExe, "-c",
            "import sys; sys.exit(0 if (3,11) <= sys.version_info[:2] < (3,13) else 1)") == 0;
        int status = supported ? Run(job, pythonExe, SetupScript) :
            Run(job, uv, "run", "--no-project", "--managed-python", "--python", "3.12", "--", "python", SetupScript);
        if (status != 0) throw new InvalidOperationException("AutoClip Studio setup failed. Check the launcher log for details.");
    }

    private static string EnsureUv(string runtimeRoot)
    {
        string tools = Path.Combine(runtimeRoot, "tools");
        string uv = Path.Combine(tools, "uv.exe");
        if (File.Exists(uv)) return uv;
        Directory.CreateDirectory(tools);
        string json = File.ReadAllText(Path.Combine(Root, "scripts", "toolchain.json"));
        var manifest = new JavaScriptSerializer().Deserialize<Dictionary<string, Dictionary<string, string>>>(json);
        var release = manifest["uv"];
        string tempRoot = Path.Combine(runtimeRoot, "temp");
        Directory.CreateDirectory(tempRoot);
        string pending = Path.Combine(tempRoot, "uv-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(pending);
        try
        {
            string archive = Path.Combine(pending, "uv.zip");
            Log("Downloading the pinned uv bootstrap");
            ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
            using (var client = new WebClient()) client.DownloadFile(release["url"], archive);
            using (var stream = File.OpenRead(archive))
                if (!String.Equals(Hash(stream), release["sha256"], StringComparison.OrdinalIgnoreCase))
                    throw new IOException("The uv download failed SHA-256 verification.");
            using (var zip = ZipFile.OpenRead(archive))
            {
                foreach (var entry in zip.Entries)
                {
                    if (entry.Name != "uv.exe") continue;
                    string staged = Path.Combine(pending, "uv.exe");
                    entry.ExtractToFile(staged);
                    File.Move(staged, uv);
                    return uv;
                }
            }
            throw new IOException("The verified uv archive does not contain uv.exe.");
        }
        finally
        {
            File.Delete(Path.Combine(pending, "uv.zip"));
            File.Delete(Path.Combine(pending, "uv.exe"));
            Directory.Delete(pending);
        }
    }

    private static int Run(WindowsJob job, string executable, params string[] arguments)
    {
        using (var process = job.Start(executable, arguments, Root, LogPath))
        {
            process.Wait(uint.MaxValue);
            return process.ExitCode();
        }
    }

    private static int Stop(string instance)
    {
        try
        {
            using (var stop = EventWaitHandle.OpenExisting(instance + "-stop"))
            {
                stop.Set();
                using (var mutex = Mutex.OpenExisting(instance))
                {
                    if (!WaitMutex(mutex, 35000)) return 1;
                    mutex.ReleaseMutex();
                }
            }
        }
        catch (WaitHandleCannotBeOpenedException) { }
        return 0;
    }

    private static bool WaitMutex(Mutex mutex, int timeout)
    {
        try { return mutex.WaitOne(timeout); }
        catch (AbandonedMutexException) { return true; }
    }

    private static string DataRoot()
    {
        string configured = Environment.GetEnvironmentVariable("AUTOCLIP_DATA_DIR");
        return String.IsNullOrWhiteSpace(configured)
            ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "AutoClip", Title)
            : Path.GetFullPath(Path.IsPathRooted(configured) ? configured : Path.Combine(Root, configured));
    }

    private static string Hash(Stream stream)
    {
        using (var sha = SHA256.Create())
            return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
    }

    private static void Log(string message)
    {
        using (var stream = new FileStream(LogPath, FileMode.Append, FileAccess.Write, FileShare.ReadWrite))
        using (var writer = new StreamWriter(stream, new UTF8Encoding(false)))
            writer.WriteLine(DateTimeOffset.Now.ToString("o") + " " + message);
    }
}
