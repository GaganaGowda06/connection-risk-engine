using System.Text.Json;

namespace RailRisk.Tests;

/// <summary>
/// Semantic JSON equality for parity checks: object key order does not matter, numbers compare by
/// value (so 1 equals 1.0), arrays compare in order. FirstDifference names the first mismatch.
/// </summary>
internal static class JsonCompare
{
    public static string? FirstDifference(JsonElement a, JsonElement b, string path = "$")
    {
        if (a.ValueKind != b.ValueKind && !(IsBool(a) && IsBool(b)))
        {
            return $"{path}: {a.ValueKind} {Short(a)} against {b.ValueKind} {Short(b)}";
        }

        switch (a.ValueKind)
        {
            case JsonValueKind.Object:
                var ka = a.EnumerateObject().Select(p => p.Name).OrderBy(x => x, StringComparer.Ordinal).ToList();
                var kb = b.EnumerateObject().Select(p => p.Name).OrderBy(x => x, StringComparer.Ordinal).ToList();
                if (!ka.SequenceEqual(kb))
                {
                    var only = ka.Except(kb).Concat(kb.Except(ka)).Take(5);
                    return $"{path}: keys differ, for example {string.Join(", ", only)}";
                }

                foreach (var name in ka)
                {
                    var d = FirstDifference(a.GetProperty(name), b.GetProperty(name), $"{path}.{name}");
                    if (d is not null)
                    {
                        return d;
                    }
                }

                return null;
            case JsonValueKind.Array:
                if (a.GetArrayLength() != b.GetArrayLength())
                {
                    return $"{path}: length {a.GetArrayLength()} against {b.GetArrayLength()}";
                }

                for (var i = 0; i < a.GetArrayLength(); i++)
                {
                    var d = FirstDifference(a[i], b[i], $"{path}[{i}]");
                    if (d is not null)
                    {
                        return d;
                    }
                }

                return null;
            case JsonValueKind.Number:
                return a.GetDouble() == b.GetDouble() ? null : $"{path}: {a.GetDouble():R} against {b.GetDouble():R}";
            case JsonValueKind.String:
                return a.GetString() == b.GetString() ? null : $"{path}: \"{a.GetString()}\" against \"{b.GetString()}\"";
            default:
                return a.ValueKind == b.ValueKind || a.GetBoolean() == b.GetBoolean() ? null : $"{path}: {Short(a)} against {Short(b)}";
        }
    }

    private static bool IsBool(JsonElement e) => e.ValueKind is JsonValueKind.True or JsonValueKind.False;

    private static string Short(JsonElement e) => e.ToString() is { Length: > 60 } s ? s[..60] : e.ToString();
}
