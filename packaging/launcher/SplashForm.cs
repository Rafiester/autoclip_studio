using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Text;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;

internal sealed class SplashController : IDisposable
{
    [DllImport("user32.dll")]
    private static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);

    private readonly EventWaitHandle _readyEvent;
    private readonly string _statusPath;
    private readonly Thread _uiThread;
    private readonly ManualResetEventSlim _formReady = new ManualResetEventSlim(false);
    private SplashForm _form;
    private volatile bool _dismissed;

    public SplashController(string root, string dataRoot, EventWaitHandle readyEvent, string statusPath)
    {
        _readyEvent = readyEvent;
        _statusPath = statusPath;
        _uiThread = new Thread(() =>
        {
            // The setup wizard and managed Qt process have separate DPI lifecycles.
            SetThreadDpiAwarenessContext(new IntPtr(-4)); // Per-monitor v2
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using (var form = new SplashForm(root, dataRoot, readyEvent, statusPath))
            {
                _form = form;
                _formReady.Set();
                if (!_dismissed)
                {
                    Application.Run(form);
                }
            }
        });
        _uiThread.SetApartmentState(ApartmentState.STA);
        _uiThread.IsBackground = true;
        _uiThread.Start();
        _formReady.Wait(1000);
    }

    public void UpdateStatus(string status, int? percent = null)
    {
        if (_dismissed || string.IsNullOrEmpty(_statusPath)) return;
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(_statusPath));
            string prefix = percent.HasValue ? Math.Max(0, Math.Min(100, percent.Value)).ToString() : "";
            File.WriteAllText(_statusPath, prefix + "|" + (status ?? ""), new UTF8Encoding(false));
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    public void DismissImmediate()
    {
        if (_dismissed) return;
        _dismissed = true;
        try { _readyEvent.Set(); } catch (ObjectDisposedException) { }
        var f = _form;
        if (f != null && f.IsHandleCreated && !f.IsDisposed)
        {
            try { f.BeginInvoke((Action)(() => { if (!f.IsDisposed) f.Close(); })); }
            catch (InvalidOperationException) { }
        }
        if (_uiThread.IsAlive)
        {
            _uiThread.Join(600);
        }
        TryDelete(_statusPath);
    }

    public void WaitUntilClosed(int timeoutMs)
    {
        if (_uiThread.IsAlive)
        {
            _uiThread.Join(timeoutMs);
        }
    }

    public void Dispose()
    {
        DismissImmediate();
        _formReady.Dispose();
    }

    private static void TryDelete(string path)
    {
        if (string.IsNullOrEmpty(path)) return;
        try { if (File.Exists(path)) File.Delete(path); } catch (IOException) { } catch (UnauthorizedAccessException) { }
    }
}

internal sealed class SplashForm : Form
{
    private const int SplashWidth = 520;
    private const int SplashHeight = 320;
    private const int WmDpiChanged = 0x02E0;

    [DllImport("Gdi32.dll", EntryPoint = "CreateRoundRectRgn")]
    private static extern IntPtr CreateRoundRectRgn(int nLeftRect, int nTopRect, int nRightRect, int nBottomRect, int nWidthEllipse, int nHeightEllipse);

    [DllImport("gdi32.dll")]
    private static extern bool DeleteObject(IntPtr handle);

    [DllImport("user32.dll")]
    private static extern uint GetDpiForWindow(IntPtr window);

    [StructLayout(LayoutKind.Sequential)]
    private struct NativeRect { public int Left, Top, Right, Bottom; }

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool SystemParametersInfo(uint uiAction, uint uiParam, ref int pvParam, uint fWinIni);

    private readonly string _root;
    private readonly string _statusPath;
    private readonly EventWaitHandle _readyEvent;
    private readonly bool _isDark;
    private readonly bool _reducedMotion;
    private readonly PrivateFontCollection _fonts = new PrivateFontCollection();
    private FontFamily _fontFamily;
    private Image _logoImage;

    private readonly System.Windows.Forms.Timer _tickTimer;
    private double _phase;
    private int? _percent;
    private string _status = "Initializing application…";
    private bool _fadingOut;
    private long _pollCounter;
    private float _deviceScale = 1f;

    public SplashForm(string root, string dataRoot, EventWaitHandle readyEvent, string statusPath)
    {
        _root = root;
        _readyEvent = readyEvent;
        _statusPath = statusPath;
        _isDark = DetectDarkTheme(dataRoot);
        _reducedMotion = DetectReducedMotion();

        LoadFonts();
        LoadLogo();

        FormBorderStyle = FormBorderStyle.None;
        AutoScaleMode = AutoScaleMode.None;
        StartPosition = FormStartPosition.CenterScreen;
        ShowInTaskbar = false;
        TopMost = true;
        DoubleBuffered = true;
        SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.OptimizedDoubleBuffer, true);
        ClientSize = new Size(SplashWidth, SplashHeight);
        BackColor = _isDark ? Color.FromArgb(26, 28, 35) : Color.White;
        _tickTimer = new System.Windows.Forms.Timer { Interval = 16 };
        _tickTimer.Tick += OnTick;
        _tickTimer.Start();
    }

    protected override void OnLoad(EventArgs e)
    {
        base.OnLoad(e);
        Rectangle workingArea = Screen.FromHandle(Handle).WorkingArea;
        ApplyDpi(GetDpiForWindow(Handle));
        Location = new Point(
            workingArea.Left + (workingArea.Width - Width) / 2,
            workingArea.Top + (workingArea.Height - Height) / 2);
    }

    protected override void WndProc(ref Message message)
    {
        if (message.Msg == WmDpiChanged)
        {
            var bounds = (NativeRect)Marshal.PtrToStructure(message.LParam, typeof(NativeRect));
            ApplyDpi((uint)(message.WParam.ToInt64() & 0xffff));
            Location = new Point(bounds.Left, bounds.Top);
            return;
        }
        base.WndProc(ref message);
    }

    private void ApplyDpi(uint dpi)
    {
        _deviceScale = dpi > 0 ? dpi / 96f : 1f;
        ClientSize = new Size((int)Math.Round(SplashWidth * _deviceScale),
                              (int)Math.Round(SplashHeight * _deviceScale));
        int corner = (int)Math.Round(20 * _deviceScale);
        IntPtr region = CreateRoundRectRgn(0, 0, ClientSize.Width + 1, ClientSize.Height + 1, corner, corner);
        if (region != IntPtr.Zero)
        {
            try { Region = Region.FromHrgn(region); }
            finally { DeleteObject(region); }
        }
        Invalidate();
    }

    private void OnTick(object sender, EventArgs e)
    {
        if (_readyEvent != null && _readyEvent.WaitOne(0))
        {
            _fadingOut = true;
        }

        if (_fadingOut)
        {
            if (_reducedMotion || Opacity <= 0.14)
            {
                _tickTimer.Stop();
                Close();
                return;
            }
            Opacity = Math.Max(0.0, Opacity - 0.16);
            return;
        }

        if (!_reducedMotion)
        {
            _phase = (_phase + 0.025) % 1.0;
        }

        if ((_pollCounter++ % 3) == 0 && !string.IsNullOrEmpty(_statusPath))
        {
            ReadStatusUpdate();
        }
        Invalidate();
    }

    private void ReadStatusUpdate()
    {
        try
        {
            if (!File.Exists(_statusPath)) return;
            string raw = File.ReadAllText(_statusPath, Encoding.UTF8).Trim();
            int sep = raw.IndexOf('|');
            if (sep >= 0)
            {
                string pctPart = raw.Substring(0, sep).Trim();
                string msgPart = raw.Substring(sep + 1).Trim();
                int parsed;
                if (int.TryParse(pctPart, out parsed))
                {
                    _percent = Math.Max(0, Math.Min(100, parsed));
                }
                else if (pctPart.Length == 0)
                {
                    _percent = null;
                }
                if (msgPart.Length > 0)
                {
                    _status = msgPart;
                }
            }
            else if (raw.Length > 0)
            {
                _status = raw;
            }
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    private void LoadFonts()
    {
        try
        {
            string fontsDir = Path.Combine(_root, "autoclip_studio", "assets", "fonts", "poppins");
            if (Directory.Exists(fontsDir))
            {
                foreach (string ttf in Directory.GetFiles(fontsDir, "*.ttf"))
                {
                    _fonts.AddFontFile(ttf);
                }
            }
            if (_fonts.Families.Length > 0)
            {
                _fontFamily = _fonts.Families[0];
            }
        }
        catch (Exception) { }
        if (_fontFamily == null)
        {
            _fontFamily = FontFamily.GenericSansSerif;
        }
    }

    private void LoadLogo()
    {
        foreach (string rel in new[] {
            Path.Combine("autoclip_studio", "assets", "symbol.png"),
            Path.Combine("autoclip_studio", "assets", "AutoClipTrans.png"),
        })
        {
            string full = Path.Combine(_root, rel);
            if (File.Exists(full))
            {
                try
                {
                    using (var fs = new FileStream(full, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
                    {
                        _logoImage = Image.FromStream(fs);
                    }
                    return;
                }
                catch (Exception) { }
            }
        }
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.ScaleTransform(_deviceScale, _deviceScale);
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
        g.InterpolationMode = InterpolationMode.HighQualityBicubic;

        Color bg = _isDark ? Color.FromArgb(26, 28, 35) : Color.White;
        Color elevated = _isDark ? Color.FromArgb(34, 36, 44) : Color.FromArgb(240, 242, 245);
        Color border = _isDark ? Color.FromArgb(67, 70, 84) : Color.FromArgb(203, 208, 218);
        Color textPrimary = _isDark ? Color.FromArgb(245, 245, 247) : Color.FromArgb(23, 24, 28);
        Color textMuted = _isDark ? Color.FromArgb(160, 165, 178) : Color.FromArgb(102, 112, 133);
        Color redPrimary = Color.FromArgb(229, 57, 53);
        Color redAccent = Color.FromArgb(255, 90, 79);

        g.Clear(bg);
        using (var borderPen = new Pen(border, 1.5f))
        {
            g.DrawPath(borderPen, RoundedRect(new RectangleF(0.8f, 0.8f, SplashWidth - 2.6f, SplashHeight - 2.6f), 14f));
        }

        // Version pill (top right)
        using (var verFont = new Font(_fontFamily, 11, FontStyle.Regular, GraphicsUnit.Pixel))
        using (var verBg = new SolidBrush(elevated))
        using (var verPen = new Pen(border, 1f))
        using (var verBrush = new SolidBrush(textMuted))
        {
            var verRect = new RectangleF(SplashWidth - 88f, 22f, 54f, 22f);
            using (var gp = RoundedRect(verRect, 6f))
            {
                g.FillPath(verBg, gp);
                g.DrawPath(verPen, gp);
            }
            var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
            g.DrawString("v1.0.0", verFont, verBrush, verRect, sf);
        }

        // Subtle animated ring + official logo
        float cx = SplashWidth / 2f;
        float cy = 84f;
        using (var ringPen = new Pen(Color.FromArgb(55, redPrimary), 2f))
        {
            g.DrawEllipse(ringPen, cx - 30f, cy - 30f, 60f, 60f);
        }
        if (!_reducedMotion)
        {
            using (var arcPen = new Pen(Color.FromArgb(200, redAccent), 2.4f) { StartCap = LineCap.Round, EndCap = LineCap.Round })
            {
                g.DrawArc(arcPen, cx - 30f, cy - 30f, 60f, 60f, (float)(_phase * 360.0), 95f);
            }
        }
        if (_logoImage != null)
        {
            g.DrawImage(_logoImage, cx - 22f, cy - 22f, 44f, 44f);
        }

        // Brand title & subtitle
        var centerSf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Near };
        using (var titleFont = new Font(_fontFamily, 25, FontStyle.Bold, GraphicsUnit.Pixel))
        using (var titleBrush = new SolidBrush(textPrimary))
        {
            g.DrawString("AutoClip Studio", titleFont, titleBrush, new RectangleF(32f, 128f, SplashWidth - 64f, 36f), centerSf);
        }
        using (var subFont = new Font(_fontFamily, 13, FontStyle.Regular, GraphicsUnit.Pixel))
        using (var mutedBrush = new SolidBrush(textMuted))
        {
            g.DrawString("AI-powered video creation", subFont, mutedBrush, new RectangleF(32f, 166f, SplashWidth - 64f, 24f), centerSf);
            g.DrawString(_status, subFont, mutedBrush, new RectangleF(36f, SplashHeight - 74f, SplashWidth - 72f, 22f), centerSf);
        }

        // Thin animated red loading bar
        var trackRect = new RectangleF(48f, SplashHeight - 40f, SplashWidth - 96f, 4.5f);
        using (var trackBg = new SolidBrush(elevated))
        using (var trackPath = RoundedRect(trackRect, 2.2f))
        {
            g.FillPath(trackBg, trackPath);
            Region oldClip = g.Clip;
            g.SetClip(trackPath);
            RectangleF fillRect;
            if (_percent.HasValue)
            {
                float w = Math.Max(8f, trackRect.Width * (_percent.Value / 100f));
                fillRect = new RectangleF(trackRect.X, trackRect.Y, w, trackRect.Height);
            }
            else
            {
                float segW = trackRect.Width * 0.34f;
                float travel = (trackRect.Width + segW) * (float)_phase - segW;
                fillRect = new RectangleF(trackRect.X + travel, trackRect.Y, segW, trackRect.Height);
            }
            using (var grad = new LinearGradientBrush(trackRect, redPrimary, redAccent, LinearGradientMode.Horizontal))
            using (var fillPath = RoundedRect(fillRect, 2.2f))
            {
                g.FillPath(grad, fillPath);
            }
            g.Clip = oldClip;
        }
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            if (_tickTimer != null) _tickTimer.Dispose();
            if (_logoImage != null) _logoImage.Dispose();
            _fonts.Dispose();
        }
        base.Dispose(disposing);
    }

    private static GraphicsPath RoundedRect(RectangleF bounds, float radius)
    {
        float d = radius * 2f;
        var path = new GraphicsPath();
        path.AddArc(bounds.X, bounds.Y, d, d, 180, 90);
        path.AddArc(bounds.Right - d, bounds.Y, d, d, 270, 90);
        path.AddArc(bounds.Right - d, bounds.Bottom - d, d, d, 0, 90);
        path.AddArc(bounds.X, bounds.Bottom - d, d, d, 90, 90);
        path.CloseFigure();
        return path;
    }

    private static bool DetectDarkTheme(string dataRoot)
    {
        try
        {
            string settingsPath = Path.Combine(dataRoot, "settings.json");
            if (File.Exists(settingsPath))
            {
                var ser = new JavaScriptSerializer();
                var map = ser.Deserialize<System.Collections.Generic.Dictionary<string, object>>(File.ReadAllText(settingsPath, Encoding.UTF8));
                if (map != null && map.ContainsKey("appearance"))
                {
                    string mode = Convert.ToString(map["appearance"] ?? "").ToLowerInvariant();
                    if (mode == "light") return false;
                    if (mode == "dark") return true;
                }
            }
        }
        catch (Exception) { }
        try
        {
            using (RegistryKey key = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"))
            {
                object val = key != null ? key.GetValue("AppsUseLightTheme") : null;
                if (val is int) return ((int)val) == 0;
            }
        }
        catch (Exception) { }
        return true;
    }

    private static bool DetectReducedMotion()
    {
        try
        {
            int enabled = 1;
            if (SystemParametersInfo(0x1042, 0, ref enabled, 0))
            {
                return enabled == 0;
            }
        }
        catch (Exception) { }
        return false;
    }
}
