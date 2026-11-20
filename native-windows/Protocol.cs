using System.Text.Json.Nodes;

namespace Zotify.WinUI;

public static class Protocol
{
    public static string Text(JsonNode? node, string key, string fallback = "") =>
        node?[key] is JsonValue v && v.TryGetValue<string>(out var s) ? s : fallback;
    public static bool Flag(JsonNode? node, string key) =>
        node?[key] is JsonValue v && v.TryGetValue<bool>(out var b) && b;
    public static double? Number(JsonNode? node, string key)
    {
        if (node?[key] is not JsonValue v) return null;
        if (v.TryGetValue<double>(out var d)) return double.IsFinite(d) ? d : null;
        if (v.TryGetValue<int>(out var i)) return i;
        if (v.TryGetValue<long>(out var l)) return l;
        return null;
    }
    public static bool ValidAuthorization(string value) =>
        Uri.TryCreate(value, UriKind.Absolute, out var u) && u.Scheme == "https" &&
        u.Host == "accounts.spotify.com" && u.AbsolutePath == "/authorize" &&
        u.UserInfo.Length == 0 && u.IsDefaultPort;
    public static double? Progress(JsonNode? node)
    {
        var value = Number(node, "overall_percent") ?? Number(node, "percent");
        if (value is null) return null;
        return Math.Clamp(value.Value, 0, Text(node, "state") == "completed" ? 100 : 99);
    }
    public static bool IsActive(JsonNode? node) => Text(node, "state") is "preparing" or "downloading" or "verifying";
}

