using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using System.Windows.Forms;

[assembly: AssemblyTitle("Universal Converter")]
[assembly: AssemblyDescription("Local file conversion and transcription")]
[assembly: AssemblyProduct("Universal Converter")]
[assembly: AssemblyVersion("1.0.0.0")]

internal static class Launcher
{
    // Use Windows command-line quoting, never a command shell.
    private static string Quote(string value) {
        var text = new StringBuilder("\"");
        int slashes = 0;
        foreach (char ch in value) {
            if (ch == '\\') { slashes++; continue; }
            if (ch == '"') text.Append('\\', slashes * 2 + 1);
            else text.Append('\\', slashes);
            text.Append(ch);
            slashes = 0;
        }
        return text.Append('\\', slashes * 2).Append('"').ToString();
    }

    [STAThread]
    private static int Main(string[] args) {
        string root = AppDomain.CurrentDomain.BaseDirectory;
#if CONSOLE
        string runtime = "python.exe";
        string prefix = "-B -X utf8 -m converter ";
#else
        string runtime = "pythonw.exe";
        string prefix = "-B -X utf8 -m converter gui -- ";
#endif
        try {
#if !CONSOLE
            // Preserve absolute long paths. Legacy .NET can reject GetFullPath beyond MAX_PATH.
            args = args.Select(a => Path.IsPathRooted(a) ? a : Path.GetFullPath(a)).ToArray();
#endif
            var info = new ProcessStartInfo(Path.Combine(root, "runtime", runtime),
                prefix + string.Join(" ", args.Select(Quote).ToArray()));
            info.UseShellExecute = false;
            info.EnvironmentVariables.Remove("PYTHONPATH");
            info.EnvironmentVariables.Remove("PYTHONHOME");
            info.EnvironmentVariables.Remove("QT_PLUGIN_PATH");
            info.EnvironmentVariables.Remove("QT_QPA_PLATFORM_PLUGIN_PATH");
#if !CONSOLE
            info.WorkingDirectory = root;
            info.CreateNoWindow = true;
#endif
            using (Process proc = Process.Start(info)) {
                proc.WaitForExit();
                if (proc.ExitCode != 0) {
#if !CONSOLE
                    MessageBox.Show("Universal Converter stopped with exit code " + proc.ExitCode +
                        ". See docs\\USER_GUIDE.md for startup diagnostics.", "Universal Converter",
                        MessageBoxButtons.OK, MessageBoxIcon.Warning);
#endif
                }
                return proc.ExitCode;
            }
        } catch (Exception e) {
#if CONSOLE
            Console.Error.WriteLine(e.Message);
#else
            MessageBox.Show("Keep the runtime and application folders beside this launcher.\n\n" + e.Message,
                            "Universal Converter", MessageBoxButtons.OK, MessageBoxIcon.Error);
#endif
            return 1;
        }
    }
}
