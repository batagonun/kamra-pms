// KAMRA for Windows: desktop launcher.
//
// Built with the C# compiler that ships with .NET Framework 4.x (C# 5), so it
// runs on any Windows 10/11 PC without installing anything:
//   csc /target:winexe /codepage:65001 /win32icon:kamra.ico /out:KAMRA.exe KAMRA.cs
//
// What it does (all hidden from the user):
//   first run  - asks for the Administrator password, imports the KAMRA WSL
//                distribution from kamra-rootfs.tar.gz, replaces its secrets
//   every run  - starts the server if it is not answering, then opens KAMRA
//                in its own window (Edge app mode)
//
// Switches:
//   --server              start the server only (Windows startup folder)
//   --stop                stop the server
//   --backup [folder]     full backup to Documents\KAMRA-Backups (or folder)
//   --restore [folder]    restore a backup folder (asks for it when omitted)
//   --remove-data         delete the KAMRA WSL distribution (all hotel data)
//   --setup               first-run setup only, no window
//   --admin-password PW   with --setup: no password prompt
//   --wsl-version 1|2     force a WSL version for the import
//   --quiet               no message boxes (automated tests)
//   --no-browser          do not open the window

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

namespace Kamra
{
    static class Launcher
    {
        const string Distro = "KAMRA";
        const int Port = 8780;
        static readonly string BaseUrl = "http://localhost:" + Port;
        static readonly string AppUrl = BaseUrl + "/kamra";

        static string appDir;
        static string dataDir;
        static string logFile;
        static bool quiet;

        [STAThread]
        static int Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            appDir = AppDomain.CurrentDomain.BaseDirectory;
            dataDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "KAMRA");
            Directory.CreateDirectory(Path.Combine(dataDir, "logs"));
            logFile = Path.Combine(dataDir, "logs", "launcher.log");

            var opts = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i];
                if (!a.StartsWith("--")) continue;
                string val = "";
                if (i + 1 < args.Length && !args[i + 1].StartsWith("--")) { val = args[i + 1]; i++; }
                opts[a.Substring(2)] = val;
            }
            quiet = opts.ContainsKey("quiet");
            Log("start: " + string.Join(" ", MaskArgs(args)));

            try
            {
                if (opts.ContainsKey("stop")) return StopServer() ? 0 : 1;
                if (opts.ContainsKey("remove-data")) return RemoveData();
                if (opts.ContainsKey("server"))
                {
                    if (!DistroExists()) return 0;
                    return StartServer(false) ? 0 : 1;
                }

                if (!DistroExists())
                {
                    string pw;
                    opts.TryGetValue("admin-password", out pw);
                    string ver;
                    opts.TryGetValue("wsl-version", out ver);
                    int r = FirstRunSetup(pw, ver);
                    if (r != 0) return r;
                }
                if (opts.ContainsKey("setup")) return StartServer(true) ? 0 : 1;

                if (opts.ContainsKey("backup"))
                {
                    string dest;
                    opts.TryGetValue("backup", out dest);
                    return Backup(dest);
                }
                if (opts.ContainsKey("restore"))
                {
                    string src;
                    opts.TryGetValue("restore", out src);
                    return Restore(src);
                }

                if (!StartServer(true)) return 1;
                if (!opts.ContainsKey("no-browser")) OpenWindow();
                return 0;
            }
            catch (Exception ex)
            {
                Log("error: " + ex);
                Error("حصلت مشكلة غير متوقعة في تشغيل KAMRA.\n\n" + ex.Message + "\n\nالتفاصيل في الملف:\n" + logFile);
                return 1;
            }
        }

        // ------------------------------------------------------------ setup

        static int FirstRunSetup(string adminPassword, string wslVersion)
        {
            string rootfs = Path.Combine(appDir, "kamra-rootfs.tar.gz");
            if (!File.Exists(rootfs))
            {
                Error("ملف نظام KAMRA مش موجود في مجلد البرنامج:\n" + rootfs + "\n\nأعد تشغيل ملف التسطيب.");
                return 2;
            }
            if (!WslPresent())
            {
                Error("مكوّن ويندوز المطلوب لتشغيل KAMRA (WSL) مش متفعّل على الجهاز.\n\nأعد تشغيل ملف التسطيب KAMRA-Setup.exe وبعدها أعد تشغيل الجهاز.");
                return 3;
            }

            if (string.IsNullOrEmpty(adminPassword))
            {
                if (quiet) { Log("setup: no admin password in quiet mode"); return 4; }
                adminPassword = PasswordForm.Ask();
                if (adminPassword == null) return 5;
            }

            string target = Path.Combine(dataDir, "wsl");
            Directory.CreateDirectory(target);

            int result = RunWithProgress("جاري تجهيز KAMRA لأول مرة. الخطوة دي بتاخد من 5 لـ 15 دقيقة، متقفلش الجهاز.", delegate
            {
                string[] versions = string.IsNullOrEmpty(wslVersion) ? new[] { "2", "1" } : new[] { wslVersion };
                bool imported = false;
                foreach (string v in versions)
                {
                    Log("import with WSL " + v);
                    int code = Run("wsl.exe", "--import " + Distro + " \"" + target + "\" \"" + rootfs + "\" --version " + v, null, 3600);
                    if (code == 0 && DistroExists()) { imported = true; break; }
                    Log("import with WSL " + v + " failed: " + code);
                    if (DistroExists()) Run("wsl.exe", "--unregister " + Distro, null, 300);
                }
                if (!imported) return 10;
                int fb = Run("wsl.exe", "-d " + Distro + " -u root -- /opt/kamra/bin/kamra-firstboot", adminPassword + "\n", 1800);
                if (fb != 0) { Log("firstboot failed: " + fb); return 11; }
                return 0;
            });

            if (result == 10)
            {
                Error("مقدرناش نجهّز نظام KAMRA على الجهاز ده.\n\nغالبًا ويندوز محتاج إعادة تشغيل بعد التسطيب، أو خاصية المحاكاة (Virtualization) مقفولة من إعدادات الجهاز.\nأعد تشغيل الجهاز وجرّب تاني.\n\nالتفاصيل في:\n" + logFile);
                return 10;
            }
            if (result == 11)
            {
                Error("النظام اتسطب لكن التجهيز الأول وقف.\n\nالتفاصيل في:\n" + logFile);
                return 11;
            }
            if (result != 0) return result;
            Info("تم تجهيز KAMRA.\n\nادخل باسم المستخدم: Administrator\nوكلمة السر اللي اخترتها دلوقتي.");
            return 0;
        }

        // ------------------------------------------------------------ server

        static bool StartServer(bool showProgress)
        {
            if (Ping()) return true;
            Log("starting server");
            var psi = new ProcessStartInfo("wsl.exe", "-d " + Distro + " -u root -- /opt/kamra/bin/kamra-start");
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.WindowStyle = ProcessWindowStyle.Hidden;
            Process.Start(psi);

            Func<int> wait = delegate
            {
                DateTime until = DateTime.Now.AddSeconds(300);
                while (DateTime.Now < until)
                {
                    if (Ping()) return 0;
                    Thread.Sleep(2000);
                }
                return 1;
            };
            int r = showProgress ? RunWithProgress("جاري تشغيل KAMRA، لحظات…", wait) : wait();
            if (r != 0)
            {
                Log("server did not answer in time");
                Error("KAMRA مردّش خلال 5 دقايق.\n\nأعد تشغيل الجهاز وجرّب تاني. لو المشكلة فضلت، ابعت الملف ده للدعم:\n" + logFile);
                return false;
            }
            Log("server is up");
            return true;
        }

        static bool StopServer()
        {
            if (!DistroExists()) return true;
            Run("wsl.exe", "-d " + Distro + " -u root -- /opt/kamra/bin/kamra-stop", null, 120);
            Run("wsl.exe", "--terminate " + Distro, null, 60);
            return true;
        }

        static bool Ping()
        {
            try
            {
                var req = (HttpWebRequest)WebRequest.Create(BaseUrl + "/api/method/ping");
                req.Timeout = 4000;
                req.Proxy = null;
                using (var resp = (HttpWebResponse)req.GetResponse())
                using (var sr = new StreamReader(resp.GetResponseStream()))
                {
                    return resp.StatusCode == HttpStatusCode.OK && sr.ReadToEnd().Contains("pong");
                }
            }
            catch { return false; }
        }

        static void OpenWindow()
        {
            string edge = FindBrowser("msedge.exe", @"Microsoft\Edge\Application\msedge.exe");
            string chrome = edge == null ? FindBrowser("chrome.exe", @"Google\Chrome\Application\chrome.exe") : null;
            string browser = edge ?? chrome;
            if (browser != null)
            {
                string profile = Path.Combine(dataDir, "window");
                Process.Start(browser, "--app=" + AppUrl + " --user-data-dir=\"" + profile + "\" --no-first-run --no-default-browser-check --start-maximized");
            }
            else
            {
                Process.Start(AppUrl);
            }
        }

        static string FindBrowser(string exe, string relative)
        {
            foreach (RegistryKey hive in new[] { Registry.LocalMachine, Registry.CurrentUser })
            {
                using (var k = hive.OpenSubKey(@"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\" + exe))
                {
                    if (k != null)
                    {
                        var v = k.GetValue("") as string;
                        if (!string.IsNullOrEmpty(v) && File.Exists(v)) return v;
                    }
                }
            }
            foreach (var root in new[] {
                Environment.GetEnvironmentVariable("ProgramFiles(x86)"),
                Environment.GetEnvironmentVariable("ProgramFiles"),
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData) })
            {
                if (string.IsNullOrEmpty(root)) continue;
                string p = Path.Combine(root, relative);
                if (File.Exists(p)) return p;
            }
            return null;
        }

        // ------------------------------------------------------------ backup

        static int Backup(string dest)
        {
            if (string.IsNullOrEmpty(dest))
                dest = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "KAMRA-Backups");
            Directory.CreateDirectory(dest);
            if (!StartServer(true)) return 1;
            var output = new StringBuilder();
            int r = RunWithProgress("جاري عمل نسخة احتياطية كاملة…", delegate
            {
                return Run("wsl.exe", "-d " + Distro + " -u root -- /opt/kamra/bin/kamra-backup \"" + dest + "\"", null, 3600, output);
            });
            if (r != 0)
            {
                Error("النسخة الاحتياطية متعملتش.\n\nالتفاصيل في:\n" + logFile);
                return 1;
            }
            string folder = LastLine(output.ToString());
            Log("backup at " + folder);
            Info("تم عمل النسخة الاحتياطية في:\n" + folder + "\n\nانسخ المجلد ده على فلاشة أو جهاز تاني.");
            if (!quiet && Directory.Exists(folder)) Process.Start("explorer.exe", "\"" + folder + "\"");
            return 0;
        }

        static int Restore(string src)
        {
            if (string.IsNullOrEmpty(src))
            {
                if (quiet) return 2;
                using (var dlg = new FolderBrowserDialog())
                {
                    dlg.Description = "اختار مجلد النسخة الاحتياطية (اسمه بيبدأ بكلمة KAMRA وبعدها التاريخ)";
                    dlg.SelectedPath = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "KAMRA-Backups");
                    if (dlg.ShowDialog() != DialogResult.OK) return 5;
                    src = dlg.SelectedPath;
                }
            }
            if (!quiet && !Confirm("الاسترجاع هيمسح البيانات الحالية في KAMRA ويحط مكانها النسخة دي:\n" + src + "\n\nتكمّل؟"))
                return 5;
            if (!StartServer(true)) return 1;
            int r = RunWithProgress("جاري استرجاع النسخة الاحتياطية…", delegate
            {
                return Run("wsl.exe", "-d " + Distro + " -u root -- /opt/kamra/bin/kamra-restore \"" + src + "\"", null, 3600);
            });
            if (r != 0)
            {
                Error("الاسترجاع موقف. البيانات الحالية ممكن تكون اتغيرت جزئيًا.\n\nالتفاصيل في:\n" + logFile);
                return 1;
            }
            Info("تم استرجاع النسخة الاحتياطية.");
            return 0;
        }

        static int RemoveData()
        {
            if (!DistroExists()) return 0;
            StopServer();
            int r = Run("wsl.exe", "--unregister " + Distro, null, 600);
            Log("unregister: " + r);
            return r == 0 ? 0 : 1;
        }

        // ------------------------------------------------------------ helpers

        static bool WslPresent()
        {
            string sys = Environment.GetFolderPath(Environment.SpecialFolder.System);
            return File.Exists(Path.Combine(sys, "wsl.exe"));
        }

        static bool DistroExists()
        {
            using (var lxss = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Lxss"))
            {
                if (lxss == null) return false;
                foreach (string name in lxss.GetSubKeyNames())
                {
                    using (var k = lxss.OpenSubKey(name))
                    {
                        if (k != null && Distro.Equals(k.GetValue("DistributionName") as string, StringComparison.OrdinalIgnoreCase))
                            return true;
                    }
                }
            }
            return false;
        }

        static int Run(string file, string arguments, string stdin, int timeoutSeconds)
        {
            return Run(file, arguments, stdin, timeoutSeconds, null);
        }

        static int Run(string file, string arguments, string stdin, int timeoutSeconds, StringBuilder capture)
        {
            Log("run: " + file + " " + arguments);
            var psi = new ProcessStartInfo(file, arguments);
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardInput = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            // wsl.exe itself writes UTF-16; programs inside the distro write UTF-8.
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            var outBuf = new StringBuilder();
            using (var p = new Process())
            {
                p.StartInfo = psi;
                p.OutputDataReceived += delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) lock (outBuf) outBuf.AppendLine(e.Data); };
                p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) lock (outBuf) outBuf.AppendLine(e.Data); };
                p.Start();
                p.BeginOutputReadLine();
                p.BeginErrorReadLine();
                if (stdin != null) p.StandardInput.Write(stdin);
                p.StandardInput.Close();
                if (!p.WaitForExit(timeoutSeconds * 1000))
                {
                    try { p.Kill(); } catch { }
                    Log("timeout");
                    return -1;
                }
                p.WaitForExit();
                string text = outBuf.ToString().Replace("\0", "");
                if (text.Length > 0) Log(text.TrimEnd());
                if (capture != null) capture.Append(text);
                Log("exit: " + p.ExitCode);
                return p.ExitCode;
            }
        }

        static string LastLine(string s)
        {
            var lines = s.Replace("\r", "").Split('\n');
            for (int i = lines.Length - 1; i >= 0; i--)
                if (lines[i].Trim().Length > 0) return lines[i].Trim();
            return "";
        }

        static int RunWithProgress(string message, Func<int> work)
        {
            if (quiet) return work();
            int result = -1;
            using (var form = new ProgressForm(message))
            {
                form.Shown += delegate
                {
                    var t = new Thread(delegate()
                    {
                        try { result = work(); }
                        catch (Exception ex) { Log("error: " + ex); result = -2; }
                        form.BeginInvoke(new Action(form.Close));
                    });
                    t.IsBackground = true;
                    t.Start();
                };
                Application.Run(form);
            }
            return result;
        }

        static IEnumerable<string> MaskArgs(string[] args)
        {
            for (int i = 0; i < args.Length; i++)
            {
                yield return args[i];
                if (args[i] == "--admin-password" && i + 1 < args.Length) { yield return "***"; i++; }
            }
        }

        static void Log(string line)
        {
            try { File.AppendAllText(logFile, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss ") + line + Environment.NewLine, Encoding.UTF8); }
            catch { }
        }

        const MessageBoxOptions Rtl = MessageBoxOptions.RtlReading | MessageBoxOptions.RightAlign;

        static void Info(string text)
        {
            Log("info: " + text.Replace("\n", " "));
            if (!quiet) MessageBox.Show(text, "KAMRA", MessageBoxButtons.OK, MessageBoxIcon.Information, MessageBoxDefaultButton.Button1, Rtl);
        }

        static void Error(string text)
        {
            Log("message: " + text.Replace("\n", " "));
            if (!quiet) MessageBox.Show(text, "KAMRA", MessageBoxButtons.OK, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button1, Rtl);
        }

        static bool Confirm(string text)
        {
            return MessageBox.Show(text, "KAMRA", MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2, Rtl) == DialogResult.Yes;
        }
    }

    class ProgressForm : Form
    {
        public ProgressForm(string message)
        {
            Text = "KAMRA";
            RightToLeft = RightToLeft.Yes;
            RightToLeftLayout = true;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = true;
            ControlBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(460, 120);
            Font = new Font("Segoe UI", 10f);
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

            var label = new Label();
            label.Text = message;
            label.AutoSize = false;
            label.SetBounds(16, 14, 428, 52);
            Controls.Add(label);

            var bar = new ProgressBar();
            bar.Style = ProgressBarStyle.Marquee;
            bar.MarqueeAnimationSpeed = 30;
            bar.SetBounds(16, 76, 428, 22);
            Controls.Add(bar);
        }
    }

    class PasswordForm : Form
    {
        TextBox pw1, pw2;
        Label note;
        public string Password;

        PasswordForm()
        {
            Text = "تجهيز KAMRA";
            RightToLeft = RightToLeft.Yes;
            RightToLeftLayout = true;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(460, 250);
            Font = new Font("Segoe UI", 10f);
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

            var intro = new Label();
            intro.Text = "اختار كلمة سر لحساب مدير النظام (Administrator).\nاكتبها في مكان آمن، هتحتاجها لإضافة الموظفين وضبط الفندق.";
            intro.SetBounds(16, 12, 428, 48);
            Controls.Add(intro);

            var l1 = new Label(); l1.Text = "كلمة السر (8 حروف على الأقل)"; l1.SetBounds(16, 66, 428, 22); Controls.Add(l1);
            pw1 = new TextBox(); pw1.UseSystemPasswordChar = true; pw1.SetBounds(16, 90, 428, 26); Controls.Add(pw1);
            var l2 = new Label(); l2.Text = "اكتبها تاني للتأكيد"; l2.SetBounds(16, 122, 428, 22); Controls.Add(l2);
            pw2 = new TextBox(); pw2.UseSystemPasswordChar = true; pw2.SetBounds(16, 146, 428, 26); Controls.Add(pw2);

            note = new Label(); note.ForeColor = Color.Black; note.SetBounds(16, 178, 428, 22); Controls.Add(note);

            var ok = new Button(); ok.Text = "متابعة"; ok.SetBounds(16, 208, 110, 30);
            ok.Click += delegate { Submit(); };
            Controls.Add(ok);
            var cancel = new Button(); cancel.Text = "إلغاء"; cancel.DialogResult = DialogResult.Cancel; cancel.SetBounds(136, 208, 110, 30);
            Controls.Add(cancel);
            AcceptButton = ok;
            CancelButton = cancel;
        }

        void Submit()
        {
            if (pw1.Text.Length < 8) { note.Text = "كلمة السر لازم تكون 8 حروف على الأقل."; return; }
            if (pw1.Text != pw2.Text) { note.Text = "الكلمتين مش متطابقين."; return; }
            if (pw1.Text.Contains("\n") || pw1.Text.Contains("\r")) { note.Text = "كلمة السر فيها حرف غير مسموح."; return; }
            Password = pw1.Text;
            DialogResult = DialogResult.OK;
            Close();
        }

        public static string Ask()
        {
            using (var f = new PasswordForm())
            {
                return f.ShowDialog() == DialogResult.OK ? f.Password : null;
            }
        }
    }
}
