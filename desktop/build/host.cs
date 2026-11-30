// MagicPro.exe: the native window for Magic Pro Desktop. A frameless WebView2 window that hosts the
// local app, with an HTML title bar (version, Update, minimise, minimise-to-tray, maximise, close)
// and a system-tray icon. It starts the Python server (python\pythonw.exe -m desktop --server-only
// --port N), holds the "MagicProDesktop" mutex the installer waits on, and kills the server on exit.
// Built by desktop/build/build.ps1 with the .NET Framework C# compiler and the WebView2 assemblies.
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: System.Reflection.AssemblyTitle("Magic Pro")]
[assembly: System.Reflection.AssemblyProduct("Magic Pro")]

static class Program
{
    const string MutexName = "MagicProDesktop";
    const string ShowEventName = "MagicProDesktopShow";

    [STAThread]
    static int Main()
    {
        bool createdNew;
        Mutex mutex = new Mutex(true, MutexName, out createdNew);
        if (!createdNew)
        {
            // another copy runs: ask it to show its window, then exit
            try { EventWaitHandle.OpenExisting(ShowEventName).Set(); }
            catch (Exception) { }
            return 0;
        }
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        try
        {
            using (MainForm form = new MainForm())
                Application.Run(form);
        }
        finally
        {
            GC.KeepAlive(mutex);
            mutex.ReleaseMutex();
        }
        return 0;
    }
}

class MainForm : Form
{
    [DllImport("user32.dll")] static extern bool ReleaseCapture();
    [DllImport("user32.dll")] static extern IntPtr SendMessage(IntPtr hWnd, int Msg, int wParam, int lParam);
    const int WM_NCLBUTTONDOWN = 0xA1, WM_NCHITTEST = 0x84, HTCAPTION = 2;
    const int HTLEFT = 10, HTRIGHT = 11, HTTOP = 12, HTTOPLEFT = 13, HTTOPRIGHT = 14,
              HTBOTTOM = 15, HTBOTTOMLEFT = 16, HTBOTTOMRIGHT = 17;
    const int RESIZE = 6;

    readonly WebView2 web = new WebView2();
    readonly NotifyIcon tray = new NotifyIcon();
    readonly string baseDir;
    int port;
    Process py;
    bool reallyClose;

    public MainForm()
    {
        baseDir = AppDomain.CurrentDomain.BaseDirectory;
        Text = "Magic Pro";
        BackColor = ColorTranslator.FromHtml("#0e0f11");
        FormBorderStyle = FormBorderStyle.None;
        StartPosition = FormStartPosition.CenterScreen;
        Size = new Size(1180, 820);
        MinimumSize = new Size(900, 620);
        Padding = new Padding(RESIZE);
        try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch (Exception) { }

        web.Dock = DockStyle.Fill;
        Controls.Add(web);

        tray.Icon = Icon;
        tray.Text = "Magic Pro";
        tray.Visible = true;
        tray.DoubleClick += delegate { ShowFromTray(); };
        ContextMenu menu = new ContextMenu();
        menu.MenuItems.Add("Show Magic Pro", delegate { ShowFromTray(); });
        menu.MenuItems.Add("Quit", delegate { QuitApp(); });
        tray.ContextMenu = menu;

        Resize += delegate
        {
            Padding = new Padding(WindowState == FormWindowState.Maximized ? 0 : RESIZE);
            PostState();
        };
        Load += OnLoad;
        FormClosing += OnClosing;

        // a second launch sets this event; show the window
        EventWaitHandle show = new EventWaitHandle(false, EventResetMode.AutoReset, Program_ShowEventName());
        ThreadPool.RegisterWaitForSingleObject(show, delegate { BeginInvoke((Action)ShowFromTray); }, null, -1, false);
    }

    static string Program_ShowEventName() { return "MagicProDesktopShow"; }

    async void OnLoad(object sender, EventArgs e)
    {
        port = FreePort();
        StartServer();
        await System.Threading.Tasks.Task.Run((Action)delegate { WaitForServer(port, 60); });
        string userData = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "MagicPro", "webview2");
        try
        {
            CoreWebView2Environment env = await CoreWebView2Environment.CreateAsync(null, userData, null);
            await web.EnsureCoreWebView2Async(env);
            web.CoreWebView2.Settings.AreDefaultContextMenusEnabled = false;
            web.CoreWebView2.Settings.IsStatusBarEnabled = false;
            web.CoreWebView2.WebMessageReceived += OnWebMessage;
            web.CoreWebView2.Navigate("http://127.0.0.1:" + port + "/");
        }
        catch (Exception ex)
        {
            // WebView2 runtime missing or failed: fall back to the default browser
            try { Process.Start("http://127.0.0.1:" + port + "/"); } catch (Exception) { }
            MessageBox.Show("Magic Pro needs the Microsoft Edge WebView2 runtime (part of Microsoft Edge). "
                + "It opened in your browser instead.\n\n" + ex.Message, "Magic Pro",
                MessageBoxButtons.OK, MessageBoxIcon.Information);
        }
    }

    void OnWebMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        string msg;
        try { msg = e.TryGetWebMessageAsString(); } catch (Exception) { return; }
        if (msg == "minimize") WindowState = FormWindowState.Minimized;
        else if (msg == "maximize") WindowState = (WindowState == FormWindowState.Maximized)
            ? FormWindowState.Normal : FormWindowState.Maximized;
        else if (msg == "tray") MinimizeToTray();
        else if (msg == "close" || msg == "quit") QuitApp();
        else if (msg == "drag") { ReleaseCapture(); SendMessage(Handle, WM_NCLBUTTONDOWN, HTCAPTION, 0); }
    }

    void PostState()
    {
        try
        {
            if (web.CoreWebView2 != null)
                web.CoreWebView2.PostWebMessageAsString(
                    WindowState == FormWindowState.Maximized ? "state:maximized" : "state:normal");
        }
        catch (Exception) { }
    }

    void MinimizeToTray()
    {
        Hide();
        ShowInTaskbar = false;
        tray.Visible = true;
    }

    void ShowFromTray()
    {
        Show();
        ShowInTaskbar = true;
        if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
        Activate();
        BringToFront();
    }

    void QuitApp()
    {
        reallyClose = true;
        Close();
    }

    void OnClosing(object sender, FormClosingEventArgs e)
    {
        // the red X and the title-bar close button quit the app; stop the server
        tray.Visible = false;
        StopServer();
    }

    // ---- the Python server ----
    void StartServer()
    {
        string pyw = Path.Combine(baseDir, "python", "pythonw.exe");
        if (!File.Exists(pyw)) { MessageBox.Show("Magic Pro is not installed correctly.", "Magic Pro"); QuitApp(); return; }
        ProcessStartInfo psi = new ProcessStartInfo(pyw, "-m desktop --server-only --port " + port);
        psi.WorkingDirectory = baseDir;
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;
        psi.EnvironmentVariables.Remove("PYTHONPATH");
        psi.EnvironmentVariables.Remove("PYTHONHOME");
        py = Process.Start(psi);
        py.EnableRaisingEvents = true;
        py.Exited += delegate
        {
            // the server stopped on its own (e.g. an update is installing): close the window too
            if (!reallyClose) try { BeginInvoke((Action)QuitApp); } catch (Exception) { }
        };
    }

    void StopServer()
    {
        try { if (py != null && !py.HasExited) py.Kill(); } catch (Exception) { }
    }

    static int FreePort()
    {
        TcpListener l = new TcpListener(System.Net.IPAddress.Loopback, 0);
        l.Start();
        int p = ((System.Net.IPEndPoint)l.LocalEndpoint).Port;
        l.Stop();
        return p;
    }

    static void WaitForServer(int port, int seconds)
    {
        DateTime end = DateTime.UtcNow.AddSeconds(seconds);
        while (DateTime.UtcNow < end)
        {
            try { using (TcpClient c = new TcpClient()) { c.Connect("127.0.0.1", port); return; } }
            catch (Exception) { Thread.Sleep(250); }
        }
    }

    // ---- frameless resize: the Padding strip around the WebView is the grab border ----
    protected override void WndProc(ref Message m)
    {
        base.WndProc(ref m);
        if (m.Msg == WM_NCHITTEST && WindowState != FormWindowState.Maximized && (int)m.Result == 1 /*HTCLIENT*/)
        {
            Point p = PointToClient(new Point(m.LParam.ToInt32() & 0xFFFF, m.LParam.ToInt32() >> 16));
            int w = ClientSize.Width, h = ClientSize.Height;
            bool left = p.X <= RESIZE, right = p.X >= w - RESIZE, top = p.Y <= RESIZE, bottom = p.Y >= h - RESIZE;
            int hit = 0;
            if (left && top) hit = HTTOPLEFT; else if (right && top) hit = HTTOPRIGHT;
            else if (left && bottom) hit = HTBOTTOMLEFT; else if (right && bottom) hit = HTBOTTOMRIGHT;
            else if (left) hit = HTLEFT; else if (right) hit = HTRIGHT;
            else if (top) hit = HTTOP; else if (bottom) hit = HTBOTTOM;
            if (hit != 0) m.Result = (IntPtr)hit;
        }
    }
}
