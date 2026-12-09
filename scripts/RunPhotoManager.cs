using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

internal static class RunPhotoManager
{
    [STAThread]
    private static int Main()
    {
        try
        {
            var project = FindProject();
            var python = Path.Combine(project.FullName, @".venv\Scripts\python.exe");
            if (!File.Exists(python))
                throw new FileNotFoundException("找不到项目的 .venv。请先准备项目的 Python 环境。", python);

            var options = new ProcessStartInfo(python, "-m photomanager")
            {
                WorkingDirectory = project.FullName,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardError = true,
                StandardErrorEncoding = Encoding.UTF8
            };
            options.EnvironmentVariables["PYTHONPATH"] = Path.Combine(project.FullName, "src");
            options.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";

            using (var app = Process.Start(options))
            {
                var error = app.StandardError.ReadToEnd();
                app.WaitForExit();
                if (app.ExitCode != 0)
                {
                    var detail = error.Trim();
                    if (detail.Length > 4000)
                        detail = detail.Substring(detail.Length - 4000);
                    MessageBox.Show("程序退出，错误码 " + app.ExitCode + "\r\n\r\n" + detail,
                                    "PhotoManager 开发启动器", MessageBoxButtons.OK, MessageBoxIcon.Error);
                }
                return app.ExitCode;
            }
        }
        catch (Exception error)
        {
            MessageBox.Show(error.Message, "PhotoManager 开发启动器", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }

    private static DirectoryInfo FindProject()
    {
        for (var folder = new DirectoryInfo(AppDomain.CurrentDomain.BaseDirectory);
             folder != null; folder = folder.Parent)
        {
            if (File.Exists(Path.Combine(folder.FullName, @"src\photomanager\__main__.py")) &&
                File.Exists(Path.Combine(folder.FullName, "pyproject.toml")))
                return folder;
        }
        throw new DirectoryNotFoundException("找不到 PhotoManager 源码。请把启动器放在项目目录或它的子目录中。");
    }
}
