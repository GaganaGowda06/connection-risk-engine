using System.Text.Json;
using System.Text.Json.Nodes;

namespace RailRisk.Tests;

/// <summary>
/// Replays the requests recorded from the Python service (dotnet/parity/record_fixtures.py) against
/// the C# service on the same ledgers and compares the answers. It needs no Python. A 422 is
/// compared on which inputs it rejected, not on the message, and uptime_s is left out.
/// </summary>
public class ReplayTests
{
    private static readonly Lazy<JsonDocument> Pairs = new(() =>
        JsonDocument.Parse(File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "fixtures", "endpoint_pairs.json"))));

    public static TheoryData<string> CaseNames()
    {
        var names = new TheoryData<string>();
        foreach (var c in Pairs.Value.RootElement.GetProperty("cases").EnumerateArray())
        {
            names.Add(c.GetProperty("name").GetString()!);
        }

        return names;
    }

    private static JsonElement CaseNamed(string name) =>
        Pairs.Value.RootElement.GetProperty("cases").EnumerateArray().First(c => c.GetProperty("name").GetString() == name);

    private static Api Start(JsonElement c)
    {
        if (c.GetProperty("ledger").GetString() == "empty")
        {
            // the Python service writes an empty ledger with just these two tables
            var dir = Path.GetDirectoryName(new TempLedger().Path_)!;
            return Api.At(dir, dir);
        }

        var edits = c.GetProperty("edits").EnumerateArray().Select(e => e.GetString()!).ToList();
        return Api.Sample(con => edits.ForEach(sql => Api.Exec(con, sql)));
    }

    private static string Url(JsonElement r)
    {
        var url = r.GetProperty("path").GetString()!;
        if (r.TryGetProperty("params", out var p))
        {
            url += "?" + string.Join("&", p.EnumerateObject().Select(kv =>
                $"{Uri.EscapeDataString(kv.Name)}={Uri.EscapeDataString(kv.Value.GetString()!)}"));
        }

        return url;
    }

    private static string? BodyJson(JsonElement r) =>
        r.TryGetProperty("raw_body", out var raw) ? raw.GetString()
        : r.TryGetProperty("body", out var b) ? b.GetRawText()
        : null;

    /// <summary>The comparable form of an answer, the same one the Python recorder writes.</summary>
    private static JsonElement Normalise(int status, JsonElement body, JsonElement request)
    {
        var path = request.GetProperty("path").GetString();
        object result;
        if (status == 422)
        {
            var detail = body.GetProperty("detail");
            object rejected = detail.ValueKind == JsonValueKind.String
                ? detail.GetString()!
                : detail.EnumerateArray()
                    .Select(d => string.Join(".", d.GetProperty("loc").EnumerateArray().Where(l => l.ValueKind == JsonValueKind.String).Select(l => l.GetString())))
                    .Distinct().OrderBy(x => x, StringComparer.Ordinal).ToList();
            result = new Dictionary<string, object?> { ["status"] = 422, ["rejected"] = rejected };
        }
        else if (request.TryGetProperty("light", out _))
        {
            result = status == 200
                ? new Dictionary<string, object?>
                {
                    ["status"] = status,
                    ["query"] = body.TryGetProperty("query", out var q) ? JsonNode.Parse(q.GetRawText()) : null,
                    ["n"] = (body.TryGetProperty("arrivals", out var a) ? a : body.GetProperty("services")).GetArrayLength(),
                }
                : new Dictionary<string, object?> { ["status"] = status };
        }
        else
        {
            var node = JsonNode.Parse(body.GetRawText())!;
            if (path == "/health")
            {
                node.AsObject().Remove("uptime_s");
            }

            result = new Dictionary<string, object?> { ["status"] = status, ["body"] = node };
        }

        return JsonSerializer.SerializeToElement(result);
    }

    [Theory]
    [MemberData(nameof(CaseNames))]
    public async Task EveryRecordedRequestGetsTheSameAnswer(string name)
    {
        var c = CaseNamed(name);
        using var api = Start(c);
        var requests = c.GetProperty("requests").EnumerateArray().ToList();
        Assert.NotEmpty(requests);
        var failures = new List<string>();
        foreach (var r in requests)
        {
            var (status, body) = await api.Send(r.GetProperty("method").GetString()!, Url(r), BodyJson(r));
            var ours = Normalise(status, body, r);
            var diff = JsonCompare.FirstDifference(ours, r.GetProperty("expect"));
            if (diff is not null)
            {
                failures.Add($"{r.GetProperty("id").GetString()}: {diff}");
            }
        }

        Assert.True(failures.Count == 0, $"{failures.Count} of {requests.Count} differ:\n" + string.Join("\n", failures.Take(10)));
    }

    [Fact]
    public void TheFixtureCoversTheStatusesAndTheBreakCases()
    {
        var all = Pairs.Value.RootElement.GetProperty("cases").EnumerateArray()
            .SelectMany(c => c.GetProperty("requests").EnumerateArray())
            .Select(r => r.GetProperty("expect").GetProperty("status").GetInt32())
            .ToHashSet();
        Assert.Superset(new HashSet<int> { 200, 404, 422, 503 }, all);
        var names = Pairs.Value.RootElement.GetProperty("cases").EnumerateArray().Select(c => c.GetProperty("name").GetString()).ToList();
        Assert.Contains("run_mismatch", names);
        Assert.Contains("missing_mct", names);
        Assert.Contains("stale_feed", names);
        Assert.Contains("empty_ledger", names);
    }
}
