using System.Collections.Concurrent;
using System.Diagnostics;
using System.Text;
using System.Text.Json.Nodes;

namespace Zotify.WinUI;

public sealed class BackendClient : IAsyncDisposable
{
    private readonly ConcurrentDictionary<string, TaskCompletionSource<JsonObject>> pending = new();
    private readonly SemaphoreSlim writeLock = new(1, 1);
    private Process? process;
    private bool closing;
    private Task? reader;
    private Task? stderr;
    public event Action<JsonObject>? Event;
    public event Action<string>? Disconnected;

    public void Start(string root)
    {
        var python = Path.Combine(root, "python", "python.exe");
        var backend = Path.Combine(root, "backend", "backend.py");
        if (!File.Exists(python) || !File.Exists(backend))
            throw new IOException("The Python runtime is missing. Keep the complete Zotify folder together.");
        var start = new ProcessStartInfo(python)
        {
            UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = root,
            RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8,
            StandardInputEncoding = new UTF8Encoding(false)
        };
        start.ArgumentList.Add("-u"); start.ArgumentList.Add(backend);
        start.Environment["PYTHONHOME"] = Path.Combine(root, "python");
        start.Environment["PYTHONPATH"] = Path.Combine(root, "backend");
        start.Environment["PYTHONNOUSERSITE"] = "1";
        start.Environment["PYTHONIOENCODING"] = "utf-8";
        start.Environment["ZOTIFY_BUNDLED"] = "1";
        start.Environment["ZOTIFY_RESOURCE_ROOT"] = root;
        start.Environment["SSL_CERT_FILE"] = Path.Combine(root, "python", "Lib", "site-packages", "certifi", "cacert.pem");
        start.Environment["PATH"] = Path.Combine(root, "bin") + Path.PathSeparator + Environment.GetEnvironmentVariable("PATH");
        process = Process.Start(start) ?? throw new IOException("The download engine could not start.");
        reader = ReadAsync(process);
        // Do not expose raw worker stderr; it can contain private protocol payloads.
        stderr = Task.Run(async () => { while (await process.StandardError.ReadLineAsync() is not null) { } });
    }

    private async Task ReadAsync(Process child)
    {
        string reason = "The download engine stopped. Close and reopen Zotify.";
        try
        {
            while (await child.StandardOutput.ReadLineAsync() is { } line)
            {
                JsonObject? message;
                try { message = JsonNode.Parse(line) as JsonObject; }
                catch { continue; }
                if (message is null) continue;
                // Queue UI delivery before releasing callers waiting for the final result.
                Event?.Invoke(message);
                if (Protocol.Text(message, "event") == "result" && pending.TryRemove(Protocol.Text(message, "id"), out var completion))
                    completion.TrySetResult(message);
            }
        }
        catch { reason = "Communication with the download engine failed. Close and reopen Zotify."; }
        finally
        {
            foreach (var item in pending.ToArray())
                if (pending.TryRemove(item.Key, out var completion)) completion.TrySetException(new IOException(reason));
            if (!closing) Disconnected?.Invoke(reason);
        }
    }

    public async Task<JsonObject> RequestAsync(string action, JsonObject? fields = null)
    {
        var child = process;
        if (child is null || child.HasExited || closing) throw new IOException("The download engine is not running.");
        var id = Guid.NewGuid().ToString("N");
        var request = fields?.DeepClone().AsObject() ?? new JsonObject();
        request["id"] = id; request["action"] = action;
        var completion = new TaskCompletionSource<JsonObject>(TaskCreationOptions.RunContinuationsAsynchronously);
        pending[id] = completion;
        try
        {
            await writeLock.WaitAsync();
            try { await child.StandardInput.WriteLineAsync(request.ToJsonString()); await child.StandardInput.FlushAsync(); }
            finally { writeLock.Release(); }
            // Media transfers can legitimately take hours. Other requests must settle.
            var result = action == "download" ? await completion.Task : await completion.Task.WaitAsync(TimeSpan.FromMinutes(6));
            if (!Protocol.Flag(result, "ok")) throw new InvalidOperationException(Protocol.Text(result, "error", "The operation did not complete."));
            return result;
        }
        finally { pending.TryRemove(id, out _); }
    }

    public async ValueTask DisposeAsync()
    {
        if (closing) return;
        closing = true;
        var child = process;
        if (child is null) return;
        try
        {
            child.StandardInput.Close(); // Backend performs cancellation and Soulseek cleanup on EOF.
            await child.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(12));
        }
        catch { try { if (!child.HasExited) child.Kill(entireProcessTree: true); } catch { } }
        if (reader is not null) { try { await reader.WaitAsync(TimeSpan.FromSeconds(2)); } catch { } }
        if (stderr is not null) { try { await stderr.WaitAsync(TimeSpan.FromSeconds(2)); } catch { } }
        child.Dispose();
    }
}

