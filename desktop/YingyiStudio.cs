using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Net.Sockets;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: AssemblyTitle("影译 Studio")]
[assembly: AssemblyDescription("本地影视翻译配音工作台")]
[assembly: AssemblyProduct("影译 Studio")]
[assembly: AssemblyVersion("0.3.1.0")]
[assembly: AssemblyFileVersion("0.3.1.0")]
[assembly: AssemblyInformationalVersion("0.3.1")]

internal static class Program
{
    public static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 16 * 1024 * 1024 };
    public static string Root;
    public static string InstanceKey;
    public static bool IsolatedPackage;
    public static bool TestMode;
    public static string TestReport;
    public static string LogPath;
    private static Mutex InstanceMutex;
    private static EventWaitHandle ActivateEvent;
    private static RegisteredWaitHandle ActivateWait;

    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    private static extern int SetCurrentProcessExplicitAppUserModelID(string id);

    [STAThread]
    private static void Main(string[] args)
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        try
        {
            Root = LocateRoot();
            IsolatedPackage = File.Exists(Path.Combine(Root, ".yingyi-isolated-workspace"));
            TestMode = args.Contains("--self-test");
            int reportIndex = Array.IndexOf(args, "--report");
            TestReport = reportIndex >= 0 && reportIndex + 1 < args.Length ? Path.GetFullPath(args[reportIndex + 1]) : Path.Combine(Root, "artifacts", "desktop-test.json");
            using (SHA256 hash = SHA256.Create())
                InstanceKey = BitConverter.ToString(hash.ComputeHash(Encoding.UTF8.GetBytes(Root.ToLowerInvariant()))).Replace("-", "").Substring(0, 16);
            if (TestMode) InstanceKey += "-test";
            Directory.CreateDirectory(Path.Combine(Root, "data", "desktop"));
            LogPath = Path.Combine(Root, "data", "desktop", "desktop.log");
            bool first;
            InstanceMutex = new Mutex(true, "Local\\YingyiStudio-" + InstanceKey, out first);
            ActivateEvent = new EventWaitHandle(false, EventResetMode.AutoReset, "Local\\YingyiStudio-Activate-" + InstanceKey);
            if (!first)
            {
                ActivateEvent.Set();
                Log("Existing desktop instance activated.");
                return;
            }
            SetCurrentProcessExplicitAppUserModelID("Yingyi.Studio.Desktop");
            using (StudioWindow window = new StudioWindow())
            {
                ActivateWait = ThreadPool.RegisterWaitForSingleObject(ActivateEvent, delegate(object state, bool timedOut)
                {
                    if (!window.IsDisposed && window.IsHandleCreated)
                        window.BeginInvoke(new Action(delegate { window.Show(); if (window.WindowState == FormWindowState.Minimized) window.WindowState = FormWindowState.Normal; window.Activate(); }));
                }, null, Timeout.Infinite, false);
                Application.Run(window);
            }
        }
        catch (Exception ex)
        {
            Log(ex.ToString());
            if (TestMode) WriteReport(new Dictionary<string, object> { { "ok", false }, { "error", ex.Message } });
            else MessageBox.Show("无法启动影译 Studio。\n\n" + ex.Message, "影译 Studio", MessageBoxButtons.OK, MessageBoxIcon.Error);
            Environment.ExitCode = 1;
        }
        finally
        {
            if (ActivateWait != null) ActivateWait.Unregister(null);
            if (ActivateEvent != null) ActivateEvent.Dispose();
            if (InstanceMutex != null) { try { InstanceMutex.ReleaseMutex(); } catch (ApplicationException) { } InstanceMutex.Dispose(); }
        }
    }

    private static string LocateRoot()
    {
        DirectoryInfo folder = new DirectoryInfo(AppDomain.CurrentDomain.BaseDirectory);
        for (int depth = 0; folder != null && depth < 5; depth++, folder = folder.Parent)
            if (File.Exists(Path.Combine(folder.FullName, "app", "main.py")) && File.Exists(Path.Combine(folder.FullName, ".venv", "Scripts", "python.exe"))) return folder.FullName;
        throw new InvalidOperationException("未找到本地运行环境。请将 desktop-app 文件夹与 app、data、.venv 一起保留在原目录。");
    }

    public static void Log(string message)
    {
        if (LogPath == null) return;
        try { File.AppendAllText(LogPath, DateTime.Now.ToString("s") + " " + message + Environment.NewLine, Encoding.UTF8); } catch (IOException) { }
    }

    public static void WriteReport(Dictionary<string, object> report)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(TestReport));
        File.WriteAllText(TestReport, Json.Serialize(report), new UTF8Encoding(false));
    }
}

internal sealed class Backend : IDisposable
{
    private readonly HttpClient client;
    private Process owned;
    private string token;
    public string Url { get; private set; }
    public bool Owned { get { return owned != null; } }

    public Backend()
    {
        client = new HttpClient(new HttpClientHandler { UseProxy = false, AllowAutoRedirect = false });
        client.Timeout = TimeSpan.FromSeconds(8);
    }

    public async Task<Dictionary<string, object>> Get(string path)
    {
        string text = await client.GetStringAsync(Url + path);
        return Program.Json.Deserialize<Dictionary<string, object>>(text);
    }

    private async Task<bool> IsThisWorkspace(string address)
    {
        try
        {
            Url = address;
            Dictionary<string, object> health = await Get("/api/health");
            if (!health.ContainsKey("local_asr") || !health.ContainsKey("system_voices") || !health.ContainsKey("ok") || !Convert.ToBoolean(health["ok"])) return false;
            // A known project proves which workspace an already-running service uses.
            string projects = Path.Combine(Program.Root, "data", "projects");
            if (!Directory.Exists(projects)) return false;
            string sample = Directory.EnumerateDirectories(projects)
                .Select(folder => Path.Combine(folder, "project.json")).FirstOrDefault(File.Exists);
            if (sample == null) return false;
            Dictionary<string, object> local = Program.Json.Deserialize<Dictionary<string, object>>(File.ReadAllText(sample, Encoding.UTF8));
            Dictionary<string, object> remote = await Get("/api/projects/" + Uri.EscapeDataString(Convert.ToString(local["id"])) + "?summary=true");
            return Convert.ToString(local["id"]) == Convert.ToString(remote["id"]) && Convert.ToString(local["created_at"]) == Convert.ToString(remote["created_at"]);
        }
        catch (Exception) { return false; }
    }

    public async Task Connect(Action<string> progress)
    {
        if (!Program.TestMode && !Program.IsolatedPackage)
        {
            progress("正在连接本地工作空间…");
            if (await IsThisWorkspace("http://127.0.0.1:8767")) { Program.Log("Reusing verified workspace service " + Url); return; }
        }
        progress("正在启动本地识别与配音服务…");
        TcpListener socket = new TcpListener(IPAddress.Loopback, 0);
        socket.Start();
        int port = ((IPEndPoint)socket.LocalEndpoint).Port;
        socket.Stop();
        Url = "http://127.0.0.1:" + port;
        byte[] bytes = new byte[32];
        using (RandomNumberGenerator random = RandomNumberGenerator.Create()) random.GetBytes(bytes);
        token = Convert.ToBase64String(bytes);
        string log = Path.Combine(Program.Root, "data", "desktop", "backend-" + port + ".log");
        ProcessStartInfo start = new ProcessStartInfo
        {
            FileName = Path.Combine(Program.Root, ".venv", "Scripts", "python.exe"),
            Arguments = "-X utf8 -m app.desktop_service --port " + port + " --parent-pid " + Process.GetCurrentProcess().Id + " --log-file \"" + log + "\"",
            WorkingDirectory = Program.Root,
            UseShellExecute = false,
            CreateNoWindow = true,
            WindowStyle = ProcessWindowStyle.Hidden
        };
        start.EnvironmentVariables["YINGYI_DESKTOP_TOKEN"] = token;
        start.EnvironmentVariables["PYTHONUTF8"] = "1";
        if (Program.TestMode)
            start.EnvironmentVariables["YINGYI_DATA_DIR"] = Path.Combine(Program.Root, "data", "desktop", "test-" + Guid.NewGuid().ToString("N"));
        owned = Process.Start(start);
        client.DefaultRequestHeaders.Add("X-Yingyi-Desktop-Token", token);
        DateTime deadline = DateTime.UtcNow.AddSeconds(60);
        while (DateTime.UtcNow < deadline)
        {
            if (owned.HasExited) throw new InvalidOperationException("本地服务启动失败。可查看 data\\desktop 中的日志。");
            try
            {
                Dictionary<string, object> status = await Get("/api/desktop/status");
                if (status.ContainsKey("owned") && Convert.ToBoolean(status["owned"])) return;
            }
            catch (HttpRequestException) { }
            catch (TaskCanceledException) { }
            await Task.Delay(350);
        }
        throw new InvalidOperationException("本地服务启动超时。请检查运行环境及 data\\desktop 中的日志。");
    }

    public async Task<bool> Busy()
    {
        if (Owned)
        {
            Dictionary<string, object> state = await Get("/api/desktop/status");
            return Convert.ToBoolean(state["busy"]);
        }
        string response = await client.GetStringAsync(Url + "/api/projects?summary=true");
        object[] projects = Program.Json.Deserialize<object[]>(response);
        foreach (Dictionary<string, object> project in projects)
        {
            Dictionary<string, object> job = project["job"] as Dictionary<string, object>;
            if (job != null && Convert.ToString(job["status"]) == "running") return true;
        }
        return false;
    }

    public async Task<bool> Stop()
    {
        if (!Owned || owned.HasExited) return true;
        HttpResponseMessage response = await client.PostAsync(Url + "/api/desktop/shutdown", new StringContent("{}", Encoding.UTF8, "application/json"));
        if (response.StatusCode == HttpStatusCode.Conflict) return false;
        response.EnsureSuccessStatusCode();
        for (int count = 0; count < 60 && !owned.HasExited; count++) await Task.Delay(100);
        return owned.HasExited;
    }

    public void Dispose() { client.Dispose(); if (owned != null) owned.Dispose(); }
}

internal sealed class StudioWindow : Form
{
    private readonly Backend backend = new Backend();
    private readonly WebView2 view = new WebView2();
    private readonly Label loading = new Label();
    private readonly ToolStripStatusLabel status = new ToolStripStatusLabel("正在启动…");
    private bool ready, closing, allowClose;

    public StudioWindow()
    {
        Text = "影译 Studio";
        Width = 1380; Height = 920; MinimumSize = new Size(980, 680);
        StartPosition = FormStartPosition.CenterScreen;
        AutoScaleMode = AutoScaleMode.Dpi;
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        BackColor = Color.FromArgb(246, 247, 242);
        MenuStrip menu = new MenuStrip { BackColor = Color.FromArgb(247, 248, 244) };
        ToolStripMenuItem file = new ToolStripMenuItem("文件");
        file.DropDownItems.Add("打开项目文件夹", null, delegate { OpenFolder(Path.Combine(Program.Root, "data", "projects")); });
        file.DropDownItems.Add("打开下载文件夹", null, delegate { OpenFolder(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Downloads")); });
        file.DropDownItems.Add(new ToolStripSeparator());
        file.DropDownItems.Add("退出", null, delegate { Close(); });
        ToolStripMenuItem help = new ToolStripMenuItem("帮助");
        help.DropDownItems.Add("使用说明", null, delegate { Process.Start(new ProcessStartInfo(Path.Combine(Program.Root, "README.md")) { UseShellExecute = true }); });
        help.DropDownItems.Add("打开运行日志", null, delegate { OpenFolder(Path.Combine(Program.Root, "data", "desktop")); });
        help.DropDownItems.Add("关于影译 Studio", null, delegate { MessageBox.Show(this, "影译 Studio " + Application.ProductVersion + " 桌面版\n\n英文电影 → 中文配音电影。\n普通中文声音 · 本地处理 · MP4 成片。\n\n自动结果为待听审初稿，暂未保留原片背景声。\n人物音色模拟为后续阶段。", "关于", MessageBoxButtons.OK, MessageBoxIcon.Information); });
        menu.Items.Add(file); menu.Items.Add(help); MainMenuStrip = menu;
        StatusStrip bottom = new StatusStrip { BackColor = Color.FromArgb(247, 248, 244) };
        bottom.Items.Add(status);
        loading.Text = "影译 Studio\n\n正在打开本地工作空间…";
        loading.Font = new Font("Microsoft YaHei UI", 18);
        loading.TextAlign = ContentAlignment.MiddleCenter;
        loading.Dock = DockStyle.Fill;
        view.Dock = DockStyle.Fill;
        view.Visible = false;
        Controls.Add(view); Controls.Add(loading); Controls.Add(bottom); Controls.Add(menu);
        Shown += async delegate { await Initialize(); };
        FormClosing += HandleWindowClosing;
        FormClosed += delegate { view.Dispose(); backend.Dispose(); };
        if (Program.TestMode) { ShowInTaskbar = false; Opacity = 0; }
    }

    private static void OpenFolder(string path)
    {
        Directory.CreateDirectory(path);
        Process.Start(new ProcessStartInfo("explorer.exe", "\"" + path + "\"") { UseShellExecute = true });
    }

    private async Task Initialize()
    {
        try
        {
            await backend.Connect(delegate(string message) { loading.Text = "影译 Studio\n\n" + message; status.Text = message; });
            string profile = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "YingyiStudio", "WebView2", Program.InstanceKey);
            CoreWebView2Environment environment = await CoreWebView2Environment.CreateAsync(null, profile, null);
            await view.EnsureCoreWebView2Async(environment);
            view.CoreWebView2.Settings.AreDevToolsEnabled = Program.TestMode;
            view.CoreWebView2.Settings.AreBrowserAcceleratorKeysEnabled = false;
            view.CoreWebView2.Settings.IsStatusBarEnabled = false;
            view.CoreWebView2.Settings.IsZoomControlEnabled = true;
            view.CoreWebView2.NavigationStarting += delegate(object sender, CoreWebView2NavigationStartingEventArgs e)
            {
                Uri target;
                if (Uri.TryCreate(e.Uri, UriKind.Absolute, out target) && target.GetLeftPart(UriPartial.Authority) == backend.Url) return;
                e.Cancel = true;
                if (Uri.TryCreate(e.Uri, UriKind.Absolute, out target) && (target.Scheme == "https" || target.Scheme == "http"))
                    Process.Start(new ProcessStartInfo(target.AbsoluteUri) { UseShellExecute = true });
            };
            view.CoreWebView2.NewWindowRequested += delegate(object sender, CoreWebView2NewWindowRequestedEventArgs e)
            {
                e.Handled = true;
                Uri target;
                if (Uri.TryCreate(e.Uri, UriKind.Absolute, out target) && (target.Scheme == "https" || target.Scheme == "http"))
                    Process.Start(new ProcessStartInfo(target.AbsoluteUri) { UseShellExecute = true });
            };
            view.CoreWebView2.PermissionRequested += delegate(object sender, CoreWebView2PermissionRequestedEventArgs e) { e.State = CoreWebView2PermissionState.Deny; };
            view.CoreWebView2.DownloadStarting += Download;
            view.CoreWebView2.ProcessFailed += delegate { status.Text = "页面进程异常，请关闭后重新打开软件；已保存项目会保留。"; };
            view.CoreWebView2.NavigationCompleted += async delegate(object sender, CoreWebView2NavigationCompletedEventArgs e)
            {
                if (!e.IsSuccess) { status.Text = "工作台加载失败，请重新打开软件。"; return; }
                ready = true;
                view.Visible = true;
                loading.Visible = false;
                status.Text = "本地工作空间  ·  自动保存  ·  " + (backend.Owned ? "桌面服务已就绪" : "已连接现有项目服务");
                if (Program.TestMode) await SelfTest();
            };
            view.CoreWebView2.Navigate(backend.Url);
        }
        catch (Exception ex)
        {
            Program.Log(ex.ToString());
            loading.Text = "无法打开影译 Studio\n\n" + ex.Message + "\n\n请查看 data\\desktop 日志。";
            status.Text = "启动失败";
            if (Program.TestMode)
            {
                Program.WriteReport(new Dictionary<string, object> { { "ok", false }, { "error", ex.Message } });
                Environment.ExitCode = 1; allowClose = true; Close();
            }
        }
    }

    private void Download(object sender, CoreWebView2DownloadStartingEventArgs e)
    {
        CoreWebView2Deferral deferred = e.GetDeferral();
        BeginInvoke(new Action(delegate
        {
            try
            {
                using (SaveFileDialog dialog = new SaveFileDialog())
                {
                    dialog.Title = "保存影译交付文件";
                    dialog.FileName = Path.GetFileName(e.ResultFilePath);
                    dialog.InitialDirectory = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Downloads");
                    dialog.OverwritePrompt = true;
                    if (dialog.ShowDialog(this) == DialogResult.OK) { e.ResultFilePath = dialog.FileName; e.Handled = true; }
                    else e.Cancel = true;
                }
            }
            finally { deferred.Complete(); }
        }));
    }

    private async void HandleWindowClosing(object sender, FormClosingEventArgs e)
    {
        if (allowClose) return;
        e.Cancel = true;
        if (closing) return;
        closing = true;
        try
        {
            if (ready)
            {
                string busy = await view.CoreWebView2.ExecuteScriptAsync("Boolean(window.yingyiDesktopState && (window.yingyiDesktopState().running || window.yingyiDesktopState().busy))");
                if (busy == "true") { status.Text = "正在处理，请等任务完成后关闭，也可以先最小化窗口。"; return; }
                await view.CoreWebView2.ExecuteScriptAsync("if(window.yingyiDesktopPrepareClose) window.yingyiDesktopPrepareClose();");
                string result = "null";
                for (int attempt = 0; attempt < 100 && result == "null"; attempt++)
                {
                    result = await view.CoreWebView2.ExecuteScriptAsync("window.yingyiDesktopCloseResult || null");
                    if (result == "null") await Task.Delay(100);
                }
                Dictionary<string, object> saved = result == "null" ? null : Program.Json.Deserialize<Dictionary<string, object>>(result);
                if (saved == null || !Convert.ToBoolean(saved["ok"]))
                {
                    MessageBox.Show(this, "项目尚未保存，请保持窗口打开并重试保存。", "保存未完成", MessageBoxButtons.OK, MessageBoxIcon.Information); return;
                }
            }
            if (backend.Url != null && await backend.Busy())
            {
                MessageBox.Show(this, "识别、配音或导出任务仍在进行。请等任务完成后关闭；也可以先最小化窗口。", "任务正在处理", MessageBoxButtons.OK, MessageBoxIcon.Information); return;
            }
            status.Text = "正在关闭本地服务…";
            if (!await backend.Stop()) { status.Text = "后台任务正在收尾，请稍后关闭。"; return; }
            allowClose = true; Close();
        }
        catch (Exception ex)
        {
            Program.Log("Closing: " + ex.Message);
            if (ready) status.Text = "未能确认保存或后台任务状态，请稍后再关闭。";
            else { allowClose = true; Close(); }
        }
        finally { closing = false; }
    }

    private async Task SelfTest()
    {
        Dictionary<string, object> report = new Dictionary<string, object>();
        try
        {
            string check = "false";
            for (int attempt = 0; attempt < 100 && check != "true"; attempt++)
            {
                check = await view.CoreWebView2.ExecuteScriptAsync("Boolean(document.getElementById('capability-note') && document.getElementById('capability-note').textContent.includes('已就绪') && window.yingyiDesktopState)");
                if (check != "true") await Task.Delay(100);
            }
            if (check != "true") throw new InvalidOperationException("工作台未进入可用状态。");
            report["ok"] = true; report["owned_backend"] = backend.Owned; report["url"] = backend.Url;
            report["webview_runtime"] = view.CoreWebView2.Environment.BrowserVersionString;
            report["title"] = await view.CoreWebView2.ExecuteScriptAsync("document.title");
            string screenshot = Path.ChangeExtension(Program.TestReport, ".png");
            Directory.CreateDirectory(Path.GetDirectoryName(screenshot));
            using (FileStream output = File.Create(screenshot)) await view.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, output);
            report["screenshot"] = screenshot;
            bool stopped = await backend.Stop();
            report["owned_backend_stopped"] = stopped;
            if (!stopped) throw new InvalidOperationException("桌面后端未完成优雅退出。");
        }
        catch (Exception ex) { report["ok"] = false; report["error"] = ex.ToString(); Environment.ExitCode = 1; }
        Program.WriteReport(report);
        allowClose = true; Close();
    }
}
