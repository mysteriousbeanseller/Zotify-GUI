using Zotify.WinUI;
using System.Diagnostics;
using System.Runtime.InteropServices.ComTypes;
using System.Reflection;

var bin = Path.GetFullPath(args[0]);
void Check(bool value, string message) { if (!value) throw new Exception(message); Console.WriteLine("PASS: " + message); }
var temporary = Path.Combine(Path.GetTempPath(), "zotify-cd-test-" + Guid.NewGuid().ToString("N"));
Directory.CreateDirectory(temporary);
try
{
    var source = Path.Combine(temporary, "test tone.wav");
    var info = new ProcessStartInfo(Path.Combine(bin, "ffmpeg.exe")) { UseShellExecute = false, CreateNoWindow = true };
    foreach (var a in new[] { "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1.23", "-ac", "1", source }) info.ArgumentList.Add(a);
    using (var p = Process.Start(info)!) { await p.WaitForExitAsync(); Check(p.ExitCode == 0, "Created mono 48kHz test input"); }
    var track = await CdBurner.InspectAsync(source, bin, default);
    Check(Math.Abs(track.Seconds - 1.23) < 0.01, "Measured source duration");
    string preparedPath;
    using (var disc = await CdBurner.PrepareAsync(new[] { track, track }, bin, new Progress<string>(), default))
    {
        preparedPath = disc.DirectoryPath;
        Check(disc.Files.Count == 2, "Preserved track count and order");
        var raw = File.ReadAllBytes(disc.Files[0]);
        Check(raw.Length == 705600, "Padded short track to four seconds / 300 CD sectors");
        Check(raw.AsSpan(217000).ToArray().All(b => b == 0), "Padding is silence");
        Check(raw.Take(10000).Any(b => b != 0), "Converted audio contains samples");
        Check(disc.Sectors == 900, "Reserved two-second gaps for both tracks");
        // Exercise the native COM IStream boundary without accessing an optical drive.
        object?[] streamArgs = { disc.Files[0], (uint)0x20, (uint)0, false, null, null };
        typeof(CdBurner).GetMethod("SHCreateStreamOnFileEx", BindingFlags.NonPublic | BindingFlags.Static)!.Invoke(null, streamArgs);
        var stream = (IStream)streamArgs[5]!;
        try { stream.Stat(out var stat, 1); Check(stat.cbSize == raw.Length, "Windows IStream exposes exact PCM bytes"); }
        finally { System.Runtime.InteropServices.Marshal.FinalReleaseComObject(stream); }
    }
    Check(!Directory.Exists(preparedPath), "Temporary PCM cleaned after use");
    using var cts = new CancellationTokenSource(); cts.Cancel();
    try { using var ignored = await CdBurner.PrepareAsync(new[] { track }, bin, new Progress<string>(), cts.Token); throw new Exception("Cancellation ignored"); }
    catch (OperationCanceledException) { Console.WriteLine("PASS: Preparation cancellation"); }
    try { using var ignored = await CdBurner.PrepareAsync(Enumerable.Repeat(track, 100).ToArray(), bin, new Progress<string>(), default); throw new Exception("Track limit ignored"); }
    catch (InvalidOperationException) { Console.WriteLine("PASS: Rejects more than 99 tracks"); }
    try { using var ignored = await CdBurner.PrepareAsync(new[] { new CdTrack(source, 4800) }, bin, new Progress<string>(), default); throw new Exception("Capacity ignored"); }
    catch (InvalidOperationException) { Console.WriteLine("PASS: Capacity includes track gaps"); }
    var drives = await CdBurner.DrivesAsync();
    Console.WriteLine($"PASS: Read-only native drive discovery ({drives.Count} compatible writers). No disc write attempted.");
}
finally { Directory.Delete(temporary, true); }

