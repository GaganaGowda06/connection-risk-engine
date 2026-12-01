using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace RailRisk.Api.Http;

/// <summary>
/// Request checks with the same rules as the Python models: a 15 digit rid, hubs BHM, MAN or BRI,
/// three letter station codes, a time as YYYY-MM-DD[ T]HH:MM, and the same numeric limits. Every
/// failure is a 422 with a list of problems. The status and the rules match Python; the wording
/// of each message does not (see DIVERGENCES.md).
/// </summary>
internal static class Validation
{
    private static readonly Regex RidPattern = new(@"^\d{15}\z", RegexOptions.Compiled);
    private static readonly Regex StationPattern = new(@"^[A-Za-z]{3}\z", RegexOptions.Compiled);
    private static readonly Regex MinutePattern = new(@"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}\z", RegexOptions.Compiled);
    private static readonly string[] Hubs = ["BHM", "MAN", "BRI"];

    public static JsonObject Problem(string type, string[] loc, string msg, object? input = null)
    {
        var o = new JsonObject
        {
            ["type"] = type,
            ["loc"] = new JsonArray(loc.Select(l => (JsonNode?)JsonValue.Create(l)).ToArray()),
            ["msg"] = msg,
        };
        if (input is not null)
        {
            o["input"] = JsonValue.Create(input.ToString());
        }

        return o;
    }

    public static ApiError Unprocessable(List<JsonObject> problems) =>
        new(422, new JsonArray(problems.Cast<JsonNode?>().ToArray()));

    /// <summary>Read a JSON object body and require the named 15 digit rid fields.</summary>
    public static async Task<Dictionary<string, string>> RidBody(HttpRequest req, params string[] fields)
    {
        string text;
        using (var reader = new StreamReader(req.Body))
        {
            text = await reader.ReadToEndAsync();
        }

        JsonElement root;
        try
        {
            using var doc = JsonDocument.Parse(text);
            root = doc.RootElement.Clone();
        }
        catch (JsonException)
        {
            throw Unprocessable([Problem("json_invalid", ["body"], "JSON decode error")]);
        }

        if (root.ValueKind != JsonValueKind.Object)
        {
            throw Unprocessable([Problem("model_attributes_type", ["body"], "Input should be a valid dictionary or object")]);
        }

        var problems = new List<JsonObject>();
        var values = new Dictionary<string, string>();
        foreach (var f in fields)
        {
            if (!root.TryGetProperty(f, out var v))
            {
                problems.Add(Problem("missing", ["body", f], "Field required"));
            }
            else if (v.ValueKind != JsonValueKind.String)
            {
                problems.Add(Problem("string_type", ["body", f], "Input should be a valid string"));
            }
            else if (!RidPattern.IsMatch(v.GetString()!))
            {
                problems.Add(Problem("string_pattern_mismatch", ["body", f], @"String should match pattern '^\d{15}$'", v.GetString()));
            }
            else
            {
                values[f] = v.GetString()!;
            }
        }

        if (problems.Count > 0)
        {
            throw Unprocessable(problems);
        }

        return values;
    }

    // The forms the Python service accepts for a whole number in a query string, found by sending
    // each form to it: surrounding spaces, a sign, leading zeros, single underscores between digits,
    // and a fraction of zeros only (5.0, 5.00). Not accepted: 5.5, 1e1, 0x5, 5., .5, full-width digits.
    private static readonly Regex WholeNumberPattern = new(@"^[+-]?[0-9]+(_[0-9]+)*(\.0+)?\z", RegexOptions.Compiled);

    internal static bool TryWholeNumber(string text, out long value)
    {
        value = 0;
        var t = text.Trim();
        if (!WholeNumberPattern.IsMatch(t))
        {
            return false;
        }

        var whole = t.Split('.')[0].Replace("_", "", StringComparison.Ordinal);
        return long.TryParse(whole, System.Globalization.NumberStyles.AllowLeadingSign, System.Globalization.CultureInfo.InvariantCulture, out value);
    }

    /// <summary>A reader over the query string that collects every problem before failing.</summary>
    public sealed class Query(IQueryCollection q)
    {
        private readonly List<JsonObject> _problems = [];

        public string? Text(string name, Regex? pattern = null, bool required = false)
        {
            var v = q[name].FirstOrDefault();
            if (v is null)
            {
                if (required)
                {
                    _problems.Add(Problem("missing", ["query", name], "Field required"));
                }

                return null;
            }

            if (pattern is not null && !pattern.IsMatch(v))
            {
                _problems.Add(Problem("string_pattern_mismatch", ["query", name], $"String should match pattern '{pattern}'", v));
                return null;
            }

            return v;
        }

        public string? Station(string name) => Text(name, StationPattern);

        public string? Minute(string name, bool required) => Text(name, MinutePattern, required);

        public string? OneOf(string name, string[] allowed, string? fallback, bool required = false)
        {
            var v = q[name].FirstOrDefault();
            if (v is null)
            {
                if (required)
                {
                    _problems.Add(Problem("missing", ["query", name], "Field required"));
                }

                return fallback;
            }

            if (!allowed.Contains(v, StringComparer.Ordinal))
            {
                _problems.Add(Problem("literal_error", ["query", name], $"Input should be {string.Join(", ", allowed.Select(a => $"'{a}'"))}", v));
                return fallback;
            }

            return v;
        }

        public string? Hub(string name) => OneOf(name, Hubs, null, required: true);

        public int Int(string name, int fallback, int min, int max)
        {
            var v = q[name].FirstOrDefault();
            if (v is null)
            {
                return fallback;
            }

            if (!TryWholeNumber(v, out var n))
            {
                _problems.Add(Problem("int_parsing", ["query", name], "Input should be a valid integer, unable to parse string as an integer", v));
                return fallback;
            }

            if (n < min || n > max)
            {
                _problems.Add(Problem(n < min ? "greater_than_equal" : "less_than_equal", ["query", name],
                    n < min ? $"Input should be greater than or equal to {min}" : $"Input should be less than or equal to {max}", v));
                return fallback;
            }

            return (int)n;
        }

        public void ThrowIfInvalid()
        {
            if (_problems.Count > 0)
            {
                throw Unprocessable(_problems);
            }
        }
    }
}
