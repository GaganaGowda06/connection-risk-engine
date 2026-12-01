using System.Text.Json;
using System.Text.RegularExpressions;

namespace RailRisk.Tests;

/// <summary>
/// GOAL test 8 for the C# service, a port of tests/test_traceability.py: every numeric or time
/// field in a response has a provenance entry, run ids and the MCT source are shown, and nothing
/// is priced.
/// </summary>
public class TraceabilityTests : IDisposable
{
    // The Python test pins the same count (tests/test_traceability.py, N_FIELDS).
    private const int NFields = 55;
    private static readonly Regex Time = new(@"^\d{4}-\d{2}-\d{2}");
    private static readonly Regex Money = new("fare|price|payout|repay|compensation|refund|pound", RegexOptions.IgnoreCase);

    private readonly Api _api = Api.Sample();

    public void Dispose() => _api.Dispose();

    private async Task<Dictionary<string, JsonElement>> Responses() => new()
    {
        ["health"] = (await _api.Get("/health")).Body,
        ["risk"] = (await _api.Post("/risk", new { rid = SampleFacts.FirstRiskRid() })).Body,
        ["connection"] = (await _api.Post("/connection", new { in_rid = SampleFacts.Rid, out_rid = SampleFacts.Out })).Body,
        ["inbound"] = (await _api.Get($"/inbound?hub=BHM&at={SampleFacts.FirstBhmArrival()}")).Body,
        ["services"] = (await _api.Get("/services?origin=BHM&dest=EUS&near=2026-10-17T19:55&by=arr&window_min=60")).Body,
    };

    private static IEnumerable<(string Path, JsonElement Value)> Leaves(JsonElement x, string path = "", bool top = true)
    {
        switch (x.ValueKind)
        {
            case JsonValueKind.Object:
                foreach (var p in x.EnumerateObject())
                {
                    if (top && p.Name == "provenance")
                    {
                        continue;
                    }

                    foreach (var l in Leaves(p.Value, path.Length == 0 ? p.Name : $"{path}.{p.Name}", false))
                    {
                        yield return l;
                    }
                }

                break;
            case JsonValueKind.Array:
                foreach (var v in x.EnumerateArray())
                {
                    foreach (var l in Leaves(v, $"{path}[]", false))
                    {
                        yield return l;
                    }
                }

                break;
            default:
                yield return (x.ValueKind is JsonValueKind.Number or JsonValueKind.String ? Regex.Replace(path, @"(\[\])+$", "") : path, x);
                break;
        }
    }

    private static bool NumericOrTime(JsonElement v) =>
        v.ValueKind == JsonValueKind.Number || (v.ValueKind == JsonValueKind.String && Time.IsMatch(v.GetString()!));

    private static IEnumerable<string> Keys(JsonElement x)
    {
        if (x.ValueKind == JsonValueKind.Object)
        {
            foreach (var p in x.EnumerateObject())
            {
                yield return p.Name;
                foreach (var k in Keys(p.Value))
                {
                    yield return k;
                }
            }
        }
        else if (x.ValueKind == JsonValueKind.Array)
        {
            foreach (var v in x.EnumerateArray())
            {
                foreach (var k in Keys(v))
                {
                    yield return k;
                }
            }
        }
    }

    [Fact]
    public async Task EveryNumericFieldHasAProvenanceEntry()
    {
        var rs = await Responses();
        int seen = 0;
        var distinct = new HashSet<(string, string)>();
        foreach (var (name, r) in rs)
        {
            var fields = r.GetProperty("provenance").GetProperty("fields");
            var sources = r.GetProperty("provenance").GetProperty("sources");
            foreach (var (path, v) in Leaves(r).Where(l => NumericOrTime(l.Value)))
            {
                seen++;
                distinct.Add((name, path));
                Assert.True(fields.TryGetProperty(path, out _), $"{name}: {path} = {v} has no provenance entry");
            }

            foreach (var f in fields.EnumerateObject())
            {
                var key = f.Value.GetString()!.Split(':')[0];
                Assert.True(sources.TryGetProperty(key, out _), $"{name}: {f.Name} names unknown source {key}");
            }
        }

        Assert.True(seen > 100);
        Assert.Equal(NFields, distinct.Count);
    }

    [Fact]
    public async Task ResponsesCarryRunIdsFreshnessAndTheMctSource()
    {
        var rs = await Responses();
        foreach (var r in rs.Values)
        {
            Assert.Equal(Api_.Arrival, r.GetProperty("ids").GetProperty("arrival_model").GetString());
            Assert.Equal(Api_.Calibration, r.GetProperty("ids").GetProperty("arrival_calibration").GetString());
            Assert.Equal(Api_.Pmiss, r.GetProperty("ids").GetProperty("pmiss_model").GetString());
            var fresh = r.TryGetProperty("freshness", out var f) ? f : r;
            Assert.False(string.IsNullOrEmpty(fresh.GetProperty("data_as_of").GetString()));
            Assert.True(fresh.TryGetProperty("stale", out _));
        }

        var mct = rs["connection"].GetProperty("provenance").GetProperty("sources").GetProperty("mct");
        Assert.StartsWith("RJTTF", mct.GetProperty("file").GetString());
        Assert.Equal(JsonValueKind.Number, mct.GetProperty("sequence").ValueKind);
        Assert.False(string.IsNullOrEmpty(mct.GetProperty("generated").GetString()));
        Assert.Equal("ok", rs["health"].GetProperty("status").GetString());
    }

    [Fact]
    public async Task TheServicePricesNothing()
    {
        foreach (var r in (await Responses()).Values)
        {
            var bad = Keys(r).Where(k => Money.IsMatch(k)).ToList();
            Assert.Empty(bad);
        }

        var src = Path.Combine(AppContext.BaseDirectory, "..", "..", "..", "..", "..", "src", "RailRisk.Api");
        var files = Directory.GetFiles(Path.GetFullPath(src), "*.cs", SearchOption.AllDirectories)
            .Where(f => !f.Contains($"{Path.DirectorySeparatorChar}obj{Path.DirectorySeparatorChar}"));
        Assert.All(files, f => Assert.DoesNotMatch(new Regex("repay", RegexOptions.IgnoreCase), File.ReadAllText(f)));
    }

    private static class Api_
    {
        public const string Arrival = RailRisk.Api.Artifacts.ArrivalRun;
        public const string Calibration = RailRisk.Api.Artifacts.CalibrationRun;
        public const string Pmiss = RailRisk.Api.Artifacts.PmissRun;
    }
}
