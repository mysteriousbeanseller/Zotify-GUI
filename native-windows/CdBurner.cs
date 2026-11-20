using System.Diagnostics;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;

namespace Zotify.WinUI;

public record CdTrack(string Path, double Seconds)
{
    public override string ToString() => $"{System.IO.Path.GetFileNameWithoutExtension(Path)}   �   {TimeSpan.FromSeconds(Seconds):mm\\:ss}";
}
public record CdDrive(string Id, string Name) { public override string ToString() => Name; }

// IMAPI objects are created, used and released on one dedicated COM apartment.
public static class CdBurner
{
    public const int SectorBytes = 2352;
    public static long PaddedBytes(long bytes) => Math.Max(300L * SectorBytes, checked((bytes + SectorBytes - 1) / SectorBytes * SectorBytes));
    public static long RequiredSectors(IEnumerable<long> lengths) => lengths.Sum(n => n / SectorBytes + 150L);
    private static dynamic Create(string name) => Activator.CreateInstance(Type.GetTypeFromProgID(name, true)!)!;
    private static void Release(object? value) { if (value is not null && Marshal.IsComObject(value)) Marshal.FinalReleaseComObject(value); }
    private static Task<T> Apartment<T>(Func<T> action)
    {
        var completion = new TaskCompletionSource<T>(TaskCreationOptions.RunContinuationsAsynchronously);
        var thread = new Thread(() => { try { completion.SetResult(action()); } catch (Exception e) { completion.SetException(e); } });
        thread.IsBackground = true; thread.SetApartmentState(ApartmentState.STA); thread.Start(); return completion.Task;
    }

    public static Task<List<CdDrive>> DrivesAsync() => Apartment(() =>
    {
        dynamic? master = null, format = null;
        var drives = new List<CdDrive>();
        try
        {
            master = Create("IMAPI2.MsftDiscMaster2"); format = Create("IMAPI2.MsftDiscFormat2TrackAtOnce");
            if (!(bool)master.IsSupportedEnvironment) return drives;
            for (int i = 0; i < (int)master.Count; i++)
            {
                dynamic? recorder = null;
                try
                {
                    string id = master[i]; recorder = Create("IMAPI2.MsftDiscRecorder2"); recorder.InitializeDiscRecorder(id);
                    if (!(bool)format.IsRecorderSupported(recorder)) continue;
                    var volumes = ((Array)recorder.VolumePathNames).Cast<object>().Select(v => v.ToString());
                    drives.Add(new CdDrive(id, $"{string.Join(" ", volumes)} {recorder.VendorId} {recorder.ProductId}".Trim()));
                }
                finally { Release(recorder); }
            }
            return drives;
        }
        finally { Release(format); Release(master); }
    });

    private static async Task<string> RunAsync(string executable, IEnumerable<string> args, CancellationToken token)
    {
        var info = new ProcessStartInfo(executable) { UseShellExecute = false, CreateNoWindow = true, RedirectStandardError = true, RedirectStandardOutput = true };
        foreach (var arg in args) info.ArgumentList.Add(arg);
        using var process = Process.Start(info) ?? throw new IOException("Could not start the audio converter.");
        var stdout = process.StandardOutput.ReadToEndAsync(); var stderr = process.StandardError.ReadToEndAsync();
        using var registration = token.Register(() => { try { if (!process.HasExited) process.Kill(true); } catch (InvalidOperationException) { } });
        await process.WaitForExitAsync();
        var text = await stdout; var error = await stderr; token.ThrowIfCancellationRequested();
        if (process.ExitCode != 0) throw new IOException("Audio conversion failed: " + error[^Math.Min(error.Length, 1200)..]);
        return text;
    }

    public static async Task<CdTrack> InspectAsync(string path, string bin, CancellationToken token)
    {
        if (!File.Exists(path)) throw new FileNotFoundException("Audio file not found.", path);
        var duration = await RunAsync(System.IO.Path.Combine(bin, "ffprobe.exe"), new[] { "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", path }, token);
        if (!double.TryParse(duration.Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out var seconds) || !double.IsFinite(seconds) || seconds <= 0 || seconds > 4800)
            throw new IOException("This file has no valid audio duration or exceeds 80 minutes.");
        return new CdTrack(path, seconds);
    }

    public sealed class PreparedDisc : IDisposable
    {
        public string DirectoryPath { get; } = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "zotify-cd-" + Guid.NewGuid().ToString("N"));
        public List<string> Files { get; } = new();
        public long Sectors => RequiredSectors(Files.Select(p => new FileInfo(p).Length));
        public void Dispose() { try { Directory.Delete(DirectoryPath, true); } catch (IOException) { } catch (UnauthorizedAccessException) { } }
    }

    public static async Task<PreparedDisc> PrepareAsync(IReadOnlyList<CdTrack> tracks, string bin, IProgress<string> progress, CancellationToken token)
    {
        if (tracks.Count is < 1 or > 99) throw new InvalidOperationException("Choose between 1 and 99 tracks.");
        if (tracks.Sum(t => Math.Max(4, t.Seconds) + 2) > 4800) throw new InvalidOperationException("The track list exceeds 80 minutes including track gaps. Remove some tracks.");
        var result = new PreparedDisc(); Directory.CreateDirectory(result.DirectoryPath);
        try
        {
            for (var i = 0; i < tracks.Count; i++)
            {
                token.ThrowIfCancellationRequested(); progress.Report($"Preparing track {i + 1} of {tracks.Count}: {System.IO.Path.GetFileName(tracks[i].Path)}");
                var target = System.IO.Path.Combine(result.DirectoryPath, $"{i:D2}.pcm");
                await RunAsync(System.IO.Path.Combine(bin, "ffmpeg.exe"), new[] { "-nostdin", "-v", "error", "-y", "-i", tracks[i].Path, "-map", "0:a:0", "-vn", "-t", "4801", "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", "-f", "s16le", target }, token);
                using (var stream = new FileStream(target, FileMode.Open, FileAccess.ReadWrite))
                {
                    if (stream.Length == 0 || stream.Length > 4800L * 176400) throw new IOException("Converted audio is empty or exceeds CD capacity.");
                    stream.SetLength(PaddedBytes(stream.Length));
                }
                result.Files.Add(target);
                if (result.Sectors > 360000) throw new IOException("Converted audio exceeds 80-minute CD capacity.");
            }
            return result;
        }
        catch { result.Dispose(); throw; }
    }

    [DllImport("shlwapi.dll", CharSet = CharSet.Unicode, PreserveSig = false)]
    private static extern void SHCreateStreamOnFileEx(string file, uint mode, uint attributes, [MarshalAs(UnmanagedType.Bool)] bool create, IStream? template, out IStream stream);

    // Cancellation waits for the current track, then closes the session normally.
    // No erase, append, or force-unlock operations are used.
    public static Task<bool> BurnAsync(CdDrive drive, PreparedDisc disc, IProgress<string> progress, CancellationToken token) => Apartment(() =>
    {
        dynamic? recorder = null, format = null;
        bool prepared = false;
        try
        {
            token.ThrowIfCancellationRequested();
            recorder = Create("IMAPI2.MsftDiscRecorder2"); recorder.InitializeDiscRecorder(drive.Id);
            format = Create("IMAPI2.MsftDiscFormat2TrackAtOnce"); format.ClientName = "Zotify Audio CD"; format.Recorder = recorder;
            if (!(bool)format.IsCurrentMediaSupported(recorder)) throw new IOException("Insert a writable blank CD-R or CD-RW in the selected drive.");
            if (!(bool)format.MediaPhysicallyBlank) throw new IOException("The disc is not blank. Zotify does not erase or append to discs.");
            format.DoNotFinalizeMedia = false; format.BufferUnderrunFreeDisabled = false;
            progress.Report("Preparing the drive and checking actual disc capacity.");
            format.PrepareMedia(); prepared = true;
            if (disc.Sectors > (int)format.FreeSectorsOnMedia) throw new IOException("The tracks do not fit on this disc. Remove tracks and try again.");
            for (var i = 0; i < disc.Files.Count; i++)
            {
                if (token.IsCancellationRequested) break;
                progress.Report($"Writing track {i + 1} of {disc.Files.Count}. Stop will finish the current track first.");
                SHCreateStreamOnFileEx(disc.Files[i], 0x20, 0, false, null, out var stream);
                try { format.AddAudioTrack(stream); }
                finally { Release(stream); }
            }
            progress.Report("Finalizing disc. Please leave the drive connected.");
            format.ReleaseMedia(); prepared = false;
            return !token.IsCancellationRequested;
        }
        finally
        {
            try { if (prepared) format!.ReleaseMedia(); }
            finally { Release(format); Release(recorder); }
        }
    });
}

