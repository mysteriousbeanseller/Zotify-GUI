using System.Text.Json.Nodes;
using Zotify.WinUI;

static void Check(bool passed, string name)
{
    if (!passed) throw new Exception("FAILED: " + name);
    Console.WriteLine("PASS: " + name);
}
Check(Protocol.ValidAuthorization("https://accounts.spotify.com/authorize?client_id=test"), "Spotify authorization accepted");
foreach (var value in new[] { "http://accounts.spotify.com/authorize", "https://accounts.spotify.com.example.org/authorize", "https://accounts.spotify.com@evil.test/authorize", "file:///C:/Windows/test.exe", "https://accounts.spotify.com:444/authorize", "https://accounts.spotify.com/other" })
    Check(!Protocol.ValidAuthorization(value), "Non-Spotify authorization rejected");
Check(Protocol.Progress(new JsonObject { ["percent"] = 100, ["state"] = "downloading" }) == 99, "Transfer bytes cannot imply verified completion");
Check(Protocol.Progress(new JsonObject { ["percent"] = 100, ["state"] = "completed" }) == 100, "Verified completion may reach 100");
Check(Protocol.Progress(new JsonObject()) is null, "Unknown progress stays indeterminate");
Check(Protocol.Progress(new JsonObject { ["overall_percent"] = 12, ["percent"] = 75 }) == 12, "Album progress takes precedence over track progress");
Check(!Protocol.Flag(new JsonObject { ["verified"] = "true" }, "verified"), "Authentication requires a boolean verification flag");

if (args.Length == 1)
{
    var profile = Path.Combine(Path.GetTempPath(), "zotify-winui-test-" + Guid.NewGuid().ToString("N"));
    Directory.CreateDirectory(profile);
    Environment.SetEnvironmentVariable("ZOTIFY_APP_HOME", profile);
    await using var client = new BackendClient();
    client.Start(Path.GetFullPath(args[0]));
    var requests = new[] { client.RequestAsync("status"), client.RequestAsync("status") };
    var results = await Task.WhenAll(requests);
    Check(results.All(r => Protocol.Flag(r, "ok")), "Concurrent responses correlate to callers");
    Check(results.All(r => r["data"]?["queue"] is JsonArray q && q.Count == 0), "Isolated profile leaves the user's queue untouched");
    try { await client.RequestAsync("save", new() { ["settings"] = new JsonObject { ["unsupported"] = true } }); throw new Exception("Invalid preferences accepted"); }
    catch (InvalidOperationException) { Console.WriteLine("PASS: Backend errors propagate to callers"); }
    var folder = Path.Combine(profile, "Music with spaces");
    await client.RequestAsync("save", new() { ["settings"] = new JsonObject { ["output"] = folder, ["format"] = "ogg", ["quality"] = "auto" } });
    var status = await client.RequestAsync("status");
    Check(Protocol.Text(status["data"]?["settings"], "output") == folder, "Paths survive JSON-lines transport");
    await client.DisposeAsync();
    Directory.Delete(profile, recursive: true);
}
Console.WriteLine("All native protocol checks passed.");

