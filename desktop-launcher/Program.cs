using System;
using System.Diagnostics;
using System.IO;

internal static class Program
{
    private const string ScriptName = "Iniciar Orquestador.ps1";

    private static int Main()
    {
        string desktopPath = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
        string repositoryPath = Path.Combine(desktopPath, "Orquestador de agentes", "v1orquestador");
        string scriptPath = Path.Combine(repositoryPath, ScriptName);
        string powerShellPath = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.System),
            @"WindowsPowerShell\v1.0\powershell.exe");

        if (!File.Exists(scriptPath))
        {
            Console.Error.WriteLine("No encuentro el lanzador de PowerShell en el repositorio:");
            Console.Error.WriteLine(scriptPath);
            Pause();
            return 1;
        }

        if (!File.Exists(powerShellPath))
        {
            Console.Error.WriteLine("No encuentro Windows PowerShell:");
            Console.Error.WriteLine(powerShellPath);
            Pause();
            return 1;
        }

        ProcessStartInfo startInfo = new ProcessStartInfo();
        startInfo.FileName = powerShellPath;
        startInfo.Arguments = "-NoLogo -NoProfile -NoExit -ExecutionPolicy Bypass -File \"" + scriptPath + "\"";
        startInfo.WorkingDirectory = repositoryPath;
        startInfo.UseShellExecute = false;

        try
        {
            using (Process process = Process.Start(startInfo))
            {
                if (process == null)
                {
                    throw new InvalidOperationException("PowerShell no devolvio un proceso.");
                }

                process.WaitForExit();
                return process.ExitCode;
            }
        }
        catch (Exception error)
        {
            Console.Error.WriteLine("No se pudo iniciar el orquestador:");
            Console.Error.WriteLine(error.Message);
            Pause();
            return 1;
        }
    }

    private static void Pause()
    {
        Console.WriteLine("Pulsa una tecla para cerrar esta ventana.");
        Console.ReadKey(true);
    }
}
