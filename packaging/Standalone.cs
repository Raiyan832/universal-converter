// Standalone Windows x64 entry point. The compiled loadable image stays small.
// A bounded, read-only stream exposes the embedded ZIP without a second ZIP on disk.
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

[assembly: AssemblyTitle("Universal Converter")]
[assembly: AssemblyDescription("Local file conversion, OCR and transcription")]
[assembly: AssemblyProduct("Universal Converter")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]

internal sealed class PayloadStream : Stream {
    private readonly FileStream image;
    internal PayloadStream() {
        image = new FileStream(Assembly.GetExecutingAssembly().Location, FileMode.Open,
            FileAccess.Read, FileShare.Read, 128 * 1024, FileOptions.SequentialScan);
        if (image.Length != Build.Offset + Build.Length) {
            image.Dispose();
            throw new InvalidDataException("This EXE is incomplete or has changed. Use a complete, trusted copy.");
        }
        Position = 0;
    }
    public override long Length { get { return Build.Length; } }
    public override long Position {
        get { return image.Position - Build.Offset; }
        set {
            if (value < 0 || value > Length) throw new IOException("Invalid package offset.");
            image.Position = Build.Offset + value;
        }
    }
    public override bool CanRead { get { return true; } }
    public override bool CanWrite { get { return false; } }
    public override bool CanSeek { get { return true; } }
    public override int Read(byte[] buffer, int offset, int count) {
        return image.Read(buffer, offset, (int)Math.Min(count, Length - Position));
    }
    public override long Seek(long offset, SeekOrigin origin) {
        long start = origin == SeekOrigin.Begin ? 0 : origin == SeekOrigin.End ? Length : Position;
        Position = checked(start + offset);
        return Position;
    }
    public override void SetLength(long length) { throw new NotSupportedException(); }
    public override void Write(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }
    public override void Flush() { }
    protected override void Dispose(bool disposing) {
        if (disposing) image.Dispose();
        base.Dispose(disposing);
    }
}

internal sealed class Payload {
    internal const string Name = "Universal Converter";
    internal const string Manifest = "SHA256SUMS.txt";
    private const string Prefix = "UniversalConverter/";
    internal readonly string Parent;
    internal readonly string Root;
    internal volatile bool Stop;
    internal Action<int, string> Progress;
    private readonly byte[] buffer = new byte[256 * 1024];
    private readonly byte[] empty = new byte[0];
    private long lastUpdate;
    internal Payload() {
        string local = Environment.GetEnvironmentVariable("LOCALAPPDATA");
        if (String.IsNullOrWhiteSpace(local) || !Path.IsPathRooted(local))
            local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        if (String.IsNullOrWhiteSpace(local) || !Path.IsPathRooted(local))
            throw new IOException("Windows could not locate the local application data folder.");
        Parent = Path.Combine(Path.GetFullPath(local), "UniversalConverter", "Apps");
        Root = Path.Combine(Parent, Build.Version + "-" + Build.ZipHash.Substring(0, 12));
    }

    private void Tick(int percent, string message, bool force = false) {
        if (Stop) throw new OperationCanceledException();
        long now = Stopwatch.GetTimestamp();
        if (Progress != null && (force || now - lastUpdate >= Stopwatch.Frequency / 10)) {
            Progress(Math.Min(100, percent), message);
            lastUpdate = now;
        }
    }

    private static void Regular(string location) {
        if ((File.GetAttributes(location) & FileAttributes.ReparsePoint) != 0)
            throw new InvalidDataException("Unexpected link in the app folder. Use a local, unlinked folder.");
    }

    private static void CheckPath(string relative) {
        if (String.IsNullOrEmpty(relative) || relative.Length > Build.MaxRelative ||
            relative.IndexOfAny(new char[]{'\\', ':', '\0', '\r', '\n', '"', '*', '?', '<', '>', '|'}) >= 0)
            throw new InvalidDataException("Invalid application file name.");
        foreach (string part in relative.Split('/')) {
            if (part.Length == 0 || part == "." || part == ".." || part.EndsWith(".") || part.EndsWith(" "))
                throw new InvalidDataException("Invalid application path.");
        }
    }

    private static string Local(string folder, string relative) {
        return Path.Combine(folder, relative.Replace('/', Path.DirectorySeparatorChar));
    }

    private static string Hex(byte[] data) {
        return BitConverter.ToString(data).Replace("-", "").ToLowerInvariant();
    }

    private static void VerifyDigest(string found, string expected, string what) {
        if (!String.Equals(found, expected, StringComparison.Ordinal))
            throw new InvalidDataException("Integrity check failed for " + what + ". Use a trusted copy of this EXE.");
    }

    private Dictionary<string, string> ParseManifest(Stream source) {
        byte[] data;
        using (MemoryStream text = new MemoryStream()) {
            source.CopyTo(text);
            data = text.ToArray();
        }
        using (SHA256 hasher = new SHA256CryptoServiceProvider())
            VerifyDigest(Hex(hasher.ComputeHash(data)), Build.ManifestHash, Manifest);
        Dictionary<string, string> index = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        using (StringReader lines = new StringReader(new UTF8Encoding(false, true).GetString(data))) {
            string row;
            while ((row = lines.ReadLine()) != null) {
                if (row.Length < 67 || row.Substring(64, 2) != "  ")
                    throw new InvalidDataException("Invalid package manifest.");
                string file = row.Substring(66);
                CheckPath(file);
                index.Add(file, row.Substring(0, 64));
            }
        }
        index.Add(Manifest, Build.ManifestHash);
        if (index.Count != Build.Count) throw new InvalidDataException("Incomplete package manifest.");
        return index;
    }

    private void ValidateZip(PayloadStream contents) {
        Tick(0, "Checking the files inside this EXE", true);
        using (SHA256 hasher = new SHA256CryptoServiceProvider()) {
            int n;
            while ((n = contents.Read(buffer, 0, buffer.Length)) > 0) {
                hasher.TransformBlock(buffer, 0, n, buffer, 0);
                Tick((int)(contents.Position * 12 / contents.Length), "Checking the files inside this EXE");
            }
            hasher.TransformFinalBlock(empty, 0, 0);
            VerifyDigest(Hex(hasher.Hash), Build.ZipHash, "the embedded package");
        }
        contents.Position = 0;
    }

    private void Unpack(string stage) {
        using (PayloadStream contents = new PayloadStream()) {
            ValidateZip(contents);
            using (ZipArchive zip = new ZipArchive(contents, ZipArchiveMode.Read, true)) {
                var seal = zip.GetEntry(Prefix + Manifest);
                if (seal == null || seal.Length != Build.ManifestLength || zip.Entries.Count != Build.Count)
                    throw new InvalidDataException("Incomplete application package.");
                Dictionary<string, string> index;
                using (Stream input = seal.Open()) index = ParseManifest(input);
                long total = 0;
                foreach (ZipArchiveEntry item in zip.Entries) {
                    if (!item.FullName.StartsWith(Prefix, StringComparison.Ordinal))
                        throw new InvalidDataException("Unexpected package directory.");
                    string name = item.FullName.Substring(Prefix.Length);
                    CheckPath(name);
                    if (!index.ContainsKey(name)) throw new InvalidDataException("Unexpected application file.");
                    total = checked(total + item.Length);
                }
                if (total != Build.Expanded) throw new InvalidDataException("Unexpected application size.");
                long written = 0;
                int files = 0;
                var dirs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                using (SHA256 hasher = new SHA256CryptoServiceProvider()) {
                    foreach (ZipArchiveEntry item in zip.Entries) {
                        string name = item.FullName.Substring(Prefix.Length);
                        string file = Local(stage, name);
                        string dir = Path.GetDirectoryName(file);
                        if (dirs.Add(dir)) {
                            Directory.CreateDirectory(dir);
                            Regular(dir);
                        }
                        long size = 0;
                        hasher.Initialize();
                        using (Stream source = item.Open())
                        using (FileStream target = new FileStream(file, FileMode.CreateNew,
                            FileAccess.Write, FileShare.None, 8192, FileOptions.SequentialScan)) {
                            int n;
                            while ((n = source.Read(buffer, 0, buffer.Length)) > 0) {
                                if (Stop) throw new OperationCanceledException();
                                target.Write(buffer, 0, n);
                                hasher.TransformBlock(buffer, 0, n, buffer, 0);
                                size += n;
                                written += n;
                                if (n >= 65536) UpdateExtraction(files, written);
                            }
                        }
                        if (size != item.Length) throw new InvalidDataException("Incomplete file: " + name);
                        hasher.TransformFinalBlock(empty, 0, 0);
                        VerifyDigest(Hex(hasher.Hash), index[name], name);
                        index.Remove(name);
                        UpdateExtraction(++files, written);
                    }
                }
                if (index.Count != 0 || written != Build.Expanded)
                    throw new InvalidDataException("Missing application files.");
            }
        }
    }

    private void UpdateExtraction(int count, long bytes) {
        int percent = 12 + (int)(43L * count / Build.Count + 43L * bytes / Build.Expanded);
        Tick(percent, "Preparing and checking " + count.ToString("N0") + " of " +
             Build.Count.ToString("N0") + " files");
    }

    // This is a new, random staging directory created by this process only.
    // Never follow directory links, clear an earlier release or touch user data.
    private static void RemoveStage(string folder) {
        Regular(folder);
        foreach (string path in Directory.EnumerateFileSystemEntries(folder)) {
            Regular(path);
            if (Directory.Exists(path)) RemoveStage(path);
            else File.Delete(path);
        }
        Directory.Delete(folder, false);
    }

    private void CheckCache(bool full) {
        Regular(Root);
        string manifest = Path.Combine(Root, Manifest);
        Regular(manifest);
        if (new FileInfo(manifest).Length != Build.ManifestLength)
            throw new InvalidDataException("The file list is incomplete.");
        Dictionary<string, string> index;
        using (Stream input = File.OpenRead(manifest)) index = ParseManifest(input);
        string[] startup = {
            "Universal Converter.exe", "uconvert.exe", "runtime/pythonw.exe", "runtime/python.exe",
            "runtime/python312.dll", "runtime/python3.dll", "runtime/python312._pth",
            "converter/__init__.py", "converter/__main__.py", "converter/ui/app.py",
            "converter/resources.py", "docs/USER_GUIDE.md", "build-info.json"
        };
        IEnumerable<string> paths = full ? index.Keys.AsEnumerable() : startup;
        int count = 0;
        using (SHA256 hasher = new SHA256CryptoServiceProvider()) {
            foreach (string relative in paths) {
                string path = Local(Root, relative);
                Regular(path);
                using (Stream f = File.OpenRead(path))
                    VerifyDigest(Hex(hasher.ComputeHash(f)), index[relative], relative);
                if (full) Tick(++count * 100 / Build.Count, "Checking installed application files");
            }
        }
    }

    internal void Prepare(bool full) {
        if (Math.Max(Root.Length + Build.MaxRelative, Parent.Length + 22 + Build.MaxRelative) > 253)
            throw new PathTooLongException("The Windows profile path is too long to unpack this version.");
        Directory.CreateDirectory(Parent);
        Regular(Path.GetDirectoryName(Parent));
        Regular(Parent);
        if (Directory.Exists(Root)) {
            if (full) using (var package = new PayloadStream()) ValidateZip(package);
            try { CheckCache(full); }
            catch (Exception ex) {
                if (!(ex is IOException || ex is InvalidDataException || ex is UnauthorizedAccessException)) throw;
                throw new IOException("The prepared app could not be verified. Close the app, rename this folder, " +
                    "and open the EXE to prepare a fresh copy.\n\n" + Root + "\n\n" + ex.Message, ex);
            }
            return;
        }
        string stage = Path.Combine(Parent, ".new-" + Guid.NewGuid().ToString("N").Substring(0, 16));
        DriveInfo drive = new DriveInfo(Path.GetPathRoot(Parent));
        if (drive.AvailableFreeSpace < Build.Expanded + 384L * 1024 * 1024)
            throw new IOException("Please free at least 3.4 GB on your Windows profile drive and try again.");
        using (FileStream gate = OpenGate()) {
            if (Directory.Exists(Root)) { CheckCache(full); return; }
            if (Directory.Exists(stage)) throw new IOException("Please restart application preparation.");
            Directory.CreateDirectory(stage);
            try {
                Regular(stage);
                Unpack(stage);
                Tick(99, "Finishing setup", true);
                Directory.Move(stage, Root);
            } finally {
                if (Directory.Exists(stage)) {
                    try { RemoveStage(stage); }
                    catch (IOException) { }
                    catch (UnauthorizedAccessException) { }
                }
            }
        }
    }

    private FileStream OpenGate() {
        try {
            string path = Path.Combine(Parent, Build.ZipHash.Substring(0, 12) + ".lock");
            if (File.Exists(path)) Regular(path);
            return new FileStream(path, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None,
                4096, FileOptions.None);
        } catch (IOException e) {
            throw new IOException("Another copy may still be preparing. Wait for it to finish and try again.",e);
        }
    }
}

internal sealed class FirstRun : Form {
    private readonly Payload app;
    private readonly ProgressBar meter = new ProgressBar();
    private readonly Label step = new Label();
    private readonly Label pct = new Label();
    private readonly Button stop = new Button();
    private readonly BackgroundWorker worker = new BackgroundWorker();
    private bool finished;
    internal Exception Failure;
    private static readonly Color Ink = Color.FromArgb(26, 46, 55);
    private static readonly Color Accent = Color.FromArgb(0, 107, 95);

    private Label Line(string text, int x, int y, int w, int h, float size, FontStyle style, Color color) {
        Label label = new Label { Text = text, AutoSize = false, UseMnemonic = false,
            Bounds = new Rectangle(x,y,w,h), Font = new Font("Segoe UI", size,style), ForeColor = color };
        Controls.Add(label);
        return label;
    }

    internal FirstRun(Payload payload) {
        app = payload;
        SuspendLayout();
        Text = Payload.Name;
        Icon = Icon.ExtractAssociatedIcon(Assembly.GetExecutingAssembly().Location);
        BackColor = Color.White;
        ForeColor = Ink;
        Font = new Font("Segoe UI",10f);
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        AutoScaleDimensions = new SizeF(96f,96f);
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(508,266);
        Controls.Add(new PictureBox {Image = Icon.ToBitmap(), Bounds = new Rectangle(26,25,40,40),
            SizeMode = PictureBoxSizeMode.Zoom, TabStop = false});
        Line("Universal Converter",79,20,398,32,16f,FontStyle.Bold,Ink);
        Line("Windows x64   /   " + Build.Version,81,52,360,24,9f,FontStyle.Regular,Accent);
        Line("Preparing your first launch",24,94,456,29,12f,FontStyle.Bold,Ink);
        step.SetBounds(25,125,377,26);
        step.Text = "Checking the local app package";
        step.UseMnemonic = false;
        step.Font = new Font("Segoe UI",9.5f);
        pct.SetBounds(404,125,76,26);
        pct.Text = "0%";
        pct.TextAlign = ContentAlignment.TopRight;
        pct.ForeColor = Accent;
        meter.SetBounds(28,155,451,10);
        meter.Minimum=0;
        meter.Maximum=100;
        meter.AccessibleName = "First launch progress";
        Line("About 3 GB will be saved on this PC.\nThe app will open automatically when ready.",
             24,192,343,56,9.5f,FontStyle.Regular,Color.FromArgb(72,92,100));
        stop.SetBounds(380,196,100,36);
        stop.Text="Cancel";
        stop.UseVisualStyleBackColor=true;
        stop.Click += delegate { CancelWork(); };
        Controls.AddRange(new Control[] {step,pct,meter,stop});
        CancelButton=stop;
        FormClosing += delegate(object sender, FormClosingEventArgs e) {
            if (!finished) { e.Cancel=true; CancelWork(); }
        };
        worker.WorkerReportsProgress=true;
        app.Progress = delegate(int percent, string message) { worker.ReportProgress(percent,message); };
        worker.ProgressChanged += delegate(object sender, ProgressChangedEventArgs e) {
            if (app.Stop) return;
            meter.Value=e.ProgressPercentage;
            step.Text=(string)e.UserState;
            pct.Text=e.ProgressPercentage.ToString(CultureInfo.CurrentCulture)+"%";
        };
        worker.DoWork += delegate { app.Prepare(false); };
        worker.RunWorkerCompleted += delegate(object sender, RunWorkerCompletedEventArgs e) {
            finished=true;
            Failure=e.Error;
            app.Progress=null;
            Close();
        };
        Shown += delegate { worker.RunWorkerAsync(); };
        ResumeLayout(true);
    }

    private void CancelWork() {
        if (finished || app.Stop) return;
        app.Stop = true;
        stop.Enabled = false;
        step.Text = "Cancelling and clearing temporary files";
    }
}

internal static class Program {
    // Follow Windows argv quoting. No shell is used for paths or user input.
    private static string Quote(string value) {
        StringBuilder s = new StringBuilder("\"");
        int count = 0;
        foreach(char c in value) {
            if(c == '\\') { count++; continue; }
            if(c == '"') s.Append('\\', count * 2 + 1);
            else s.Append('\\', count);
            s.Append(c);
            count = 0;
        }
        return s.Append('\\',count*2).Append('"').ToString();
    }

    private static int Launch(Payload app, bool cli, string[] args) {
        string file = Path.Combine(app.Root, "runtime", cli ? "python.exe" : "pythonw.exe");
        if (!cli) args = args.Select(s => Path.IsPathRooted(s) ? s : Path.GetFullPath(s)).ToArray();
        var info = new ProcessStartInfo(file, "-B -X utf8 -m converter " + (cli ? "" : "gui -- ") +
            string.Join(" ", args.Select(Quote).ToArray()));
        info.UseShellExecute=false;
        info.CreateNoWindow=true;
        info.WorkingDirectory=cli ? Environment.CurrentDirectory : app.Root;
        foreach(string key in new [] {"PYTHONHOME","PYTHONPATH","QT_PLUGIN_PATH","QT_QPA_PLATFORM_PLUGIN_PATH"})
            info.EnvironmentVariables.Remove(key);
        info.RedirectStandardOutput=cli;
        info.RedirectStandardError=cli;
        using(Process p = Process.Start(info)) {
            if(cli) {
                Task output = p.StandardOutput.BaseStream.CopyToAsync(Console.OpenStandardOutput());
                Task errors = p.StandardError.BaseStream.CopyToAsync(Console.OpenStandardError());
                Task.WaitAll(output,errors);
            }
            p.WaitForExit();
            if (!cli && p.ExitCode!=0)
                throw new IOException("The application stopped with exit code " + p.ExitCode +
                    ". See the startup section in\n" + Path.Combine(app.Root,"docs","USER_GUIDE.md"));
            return p.ExitCode;
        }
    }

    [STAThread]
    private static int Main(string[] args) {
        bool cli=args.Length>0 && args[0]=="--cli";
        bool verify=args.Length==1 && args[0]=="--verify";
        try {
            Payload app=new Payload();
            if (verify || cli || Directory.Exists(app.Root)) app.Prepare(verify);
            else {
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                using(FirstRun form=new FirstRun(app)) {
                    Application.Run(form);
                    if (app.Stop || form.Failure is OperationCanceledException) return 0;
                    if (form.Failure!=null) throw form.Failure;
                }
            }
            if (verify) {
                Console.WriteLine("Verified {0} files for Universal Converter {1}.",Build.Count,Build.Version);
                return 0;
            }
            return Launch(app,cli,cli ? args.Skip(1).ToArray() : args);
        } catch(Exception error) {
            if (cli || verify) Console.Error.WriteLine(error.Message);
            else MessageBox.Show(error.Message, Payload.Name, MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return 1;
        }
    }
}
