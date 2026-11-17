using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;
class Launcher {
    [STAThread] static int Main(string[] args) {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        var start = new ProcessStartInfo(Path.Combine(root, "python", "pythonw.exe"));
        start.UseShellExecute = false;
        start.CreateNoWindow = true;
        start.WorkingDirectory = root;
        start.Arguments = "\"" + Path.Combine(root, "backend", "app.py") + "\"";
        foreach (string arg in args) start.Arguments += " \"" + arg.Replace("\"", "") + "\"";
        start.EnvironmentVariables["PYTHONHOME"] = Path.Combine(root, "python");
        start.EnvironmentVariables["PYTHONPATH"] = Path.Combine(root, "backend");
        start.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
        start.EnvironmentVariables["ZOTIFY_BUNDLED"] = "1";
        start.EnvironmentVariables["ZOTIFY_RESOURCE_ROOT"] = root;
        start.EnvironmentVariables["SSL_CERT_FILE"] = Path.Combine(root, "python", "Lib", "site-packages", "certifi", "cacert.pem");
        start.EnvironmentVariables["PATH"] = Path.Combine(root, "bin") + ";" + Environment.GetEnvironmentVariable("PATH");
        try { using (var process = Process.Start(start)) { process.WaitForExit(); return process.ExitCode; } }
        catch (Exception error) { MessageBox.Show(error.Message, "Zotify could not open"); return 1; }
    }
}
