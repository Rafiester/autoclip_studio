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
    private const int SplashWidth = 440;
    private const int SplashHeight = 204;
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
    private FontFamily _lightFamily;
    private FontFamily _regularFamily;
    private Image _logoImage;

    private readonly System.Windows.Forms.Timer _tickTimer;
    private double _phase;
    private int? _percent = 0;
    private float _displayProgress = 0f;
    private string _status = "Waking Up the Beast...";
    private int _altTick = 0;
    private int _altIndex = 0;
    private bool _fadingOut;
    private long _pollCounter;
    private float _deviceScale = 1f;

    private static readonly string[] AltMessages = new[]
    {
        "Deploying Tactical Brain Cells...",
        "Bribing the Render Engine...",
        "Calculating Questionable Decisions...",
        "Turning Chaos Into Content...",
        "Downloading More Patience...",
        "Unpacking the Secret Sauce...",
        "Summoning Unreasonable Power...",
        "Performing Digital Witchcraft...",
        "Warming Up the Clip Factory...",
        "Making FFmpeg Behave...",
        "Letting the CPU Cook...",
        "Preparing Maximum Cinema...",
    };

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
            float target = (_percent ?? 0) / 100f;
            _displayProgress += (target - _displayProgress) * 0.22f;
            if (Math.Abs(target - _displayProgress) < 0.005f)
            {
                _displayProgress = target;
            }
            if ((++_altTick % 156) == 0 && (_percent ?? 0) < 100)
            {
                _status = AltMessages[_altIndex++ % AltMessages.Length];
            }
        }
        else
        {
            _displayProgress = (_percent ?? 0) / 100f;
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
                if (msgPart.Length > 0 && msgPart != _status)
                {
                    _status = msgPart;
                    _altTick = 0;
                }
            }
            else if (raw.Length > 0 && raw != _status)
            {
                _status = raw;
                _altTick = 0;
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
            foreach (FontFamily fam in _fonts.Families)
            {
                if (fam.Name.Equals("Poppins Light", StringComparison.OrdinalIgnoreCase))
                {
                    _lightFamily = fam;
                }
                else if (fam.Name.Equals("Poppins", StringComparison.OrdinalIgnoreCase))
                {
                    _regularFamily = fam;
                }
            }
            if (_regularFamily == null && _fonts.Families.Length > 0)
            {
                _regularFamily = _fonts.Families[0];
            }
            if (_lightFamily == null)
            {
                _lightFamily = _regularFamily;
            }
        }
        catch (Exception) { }
        if (_regularFamily == null)
        {
            _regularFamily = FontFamily.GenericSansSerif;
        }
        if (_lightFamily == null)
        {
            _lightFamily = _regularFamily;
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

        Color bg = _isDark ? Color.FromArgb(24, 24, 29) : Color.White;
        Color elevated = _isDark ? Color.FromArgb(39, 41, 50) : Color.FromArgb(240, 242, 245);
        Color border = _isDark ? Color.FromArgb(56, 58, 68) : Color.FromArgb(203, 208, 218);
        Color textPrimary = _isDark ? Color.FromArgb(245, 245, 247) : Color.FromArgb(23, 24, 28);
        Color textMuted = _isDark ? Color.FromArgb(164, 168, 180) : Color.FromArgb(102, 112, 133);
        Color redPrimary = Color.FromArgb(229, 57, 53);
        Color redAccent = Color.FromArgb(255, 90, 79);

        g.Clear(bg);
        using (var borderPen = new Pen(border, 1.2f))
        {
            g.DrawPath(borderPen, RoundedRect(new RectangleF(0.8f, 0.8f, SplashWidth - 2.4f, SplashHeight - 2.4f), 16f));
        }

        // Centered logo ring + rounded emblem (56 px slot at y=26..82)
        float cx = SplashWidth / 2f;
        float cy = 54f;
        using (var ringPen = new Pen(Color.FromArgb(_reducedMotion ? 45 : 65, redPrimary), 2f))
        {
            g.DrawEllipse(ringPen, cx - 26f, cy - 26f, 52f, 52f);
        }
        if (!_reducedMotion)
        {
            using (var arcPen = new Pen(Color.FromArgb(200, redAccent), 2.2f) { StartCap = LineCap.Round, EndCap = LineCap.Round })
            {
                g.DrawArc(arcPen, cx - 26f, cy - 26f, 52f, 52f, (float)(_phase * 360.0), 95f);
            }
        }
        if (_logoImage != null)
        {
            Region oldLogoClip = g.Clip;
            var logoRect = new RectangleF(cx - 19f, cy - 19f, 38f, 38f);
            using (var logoPath = RoundedRect(logoRect, 10f))
            {
                g.SetClip(logoPath);
                g.DrawImage(_logoImage, logoRect);
            }
            g.Clip = oldLogoClip;
        }

        // Application name in Poppins Light (300)
        var centerSf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Near };
        using (var titleFont = new Font(_lightFamily, 22, FontStyle.Regular, GraphicsUnit.Pixel))
        using (var titleBrush = new SolidBrush(textPrimary))
        {
            g.DrawString("AutoClip Studio", titleFont, titleBrush, new RectangleF(28f, 92f, SplashWidth - 56f, 32f), centerSf);
        }

        // Dynamic playful loading message (left) & percentage (right) in Poppins Regular (400)
        float padX = 28f;
        float rowW = SplashWidth - 2f * padX;
        string pctText = ((_percent ?? 0)) + "%";
        var leftSf = new StringFormat
        {
            Alignment = StringAlignment.Near,
            LineAlignment = StringAlignment.Center,
            Trimming = StringTrimming.EllipsisCharacter,
            FormatFlags = StringFormatFlags.NoWrap,
        };
        var rightSf = new StringFormat
        {
            Alignment = StringAlignment.Far,
            LineAlignment = StringAlignment.Center,
            FormatFlags = StringFormatFlags.NoWrap,
        };
        using (var rowFont = new Font(_regularFamily, 12, FontStyle.Regular, GraphicsUnit.Pixel))
        using (var mutedBrush = new SolidBrush(textMuted))
        {
            g.DrawString(_status, rowFont, mutedBrush, new RectangleF(padX, 142f, rowW - 48f, 20f), leftSf);
            g.DrawString(pctText, rowFont, mutedBrush, new RectangleF(SplashWidth - padX - 48f, 142f, 48f, 20f), rightSf);
        }

        // Thin rounded solid red loading bar
        var trackRect = new RectangleF(padX, 170f, rowW, 4f);
        using (var trackBg = new SolidBrush(elevated))
        using (var trackPath = RoundedRect(trackRect, 2f))
        {
            g.FillPath(trackBg, trackPath);
            if (_displayProgress > 0f)
            {
                Region oldClip = g.Clip;
                g.SetClip(trackPath);
                float fillW = Math.Max(6f, trackRect.Width * Math.Max(0f, Math.Min(1f, _displayProgress)));
                var fillRect = new RectangleF(trackRect.X, trackRect.Y, fillW, trackRect.Height);
                using (var fillBrush = new SolidBrush(redPrimary))
                using (var fillPath = RoundedRect(fillRect, 2f))
                {
                    g.FillPath(fillBrush, fillPath);
                }
                g.Clip = oldClip;
            }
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
