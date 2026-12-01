using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace RailRisk.Tests;

/// <summary>The service under damage: it refuses or says why, it never shows a number it cannot source.</summary>
public class BreakTests
{
    private static void EditMeta(Microsoft.Data.Sqlite.SqliteConnection con, string key, Action<JsonNode> edit)
    {
        var v = JsonNode.Parse(Api.Scalar(con, $"select v from meta where k='{key}'"))!;
        edit(v);
        Api.Exec(con, $"update meta set v='{v.ToJsonString()}' where k='{key}'");
    }

    [Fact]
    public async Task AMissingMctSourceRefusesAConnectionAndStillAnswersRisk()
    {
        using var api = Api.Sample(con => Api.Exec(con, "delete from meta where k='provenance'"));
        var (status, body) = await api.Post("/connection", new { in_rid = SampleFacts.Rid, out_rid = SampleFacts.Out });
        Assert.Equal(503, status);
        Assert.Contains("mct_min has no source", body.GetProperty("detail").GetString());

        var (_, h) = await api.Get("/health");
        Assert.Equal("degraded", h.GetProperty("status").GetString());
        Assert.Contains(h.GetProperty("problems").EnumerateArray(), p => p.GetString()!.Contains("no MCT source"));
        Assert.Equal(200, (await api.Post("/risk", new { rid = SampleFacts.FirstRiskRid() })).Status);
    }

    [Fact]
    public async Task ALedgerWithNoRecordedRunsIsShownNotHidden()
    {
        using var api = Api.Sample(con => EditMeta(con, "provenance", n => n.AsObject().Remove("runs")));
        var (status, r) = await api.Post("/connection", new { in_rid = SampleFacts.Rid, out_rid = SampleFacts.Out });
        Assert.Equal(200, status);
        var runs = r.GetProperty("provenance").GetProperty("sources").GetProperty("ledger_runs");
        Assert.Equal(JsonValueKind.Null, runs.GetProperty("matches_service").ValueKind);
    }

    [Fact]
    public async Task ARunThatDoesNotMatchRefusesEveryAnswerAndDegradesHealth()
    {
        using var api = Api.Sample(con => EditMeta(con, "provenance", n => n["runs"]!["pmiss_model"] = new string('0', 32)));
        var at = SampleFacts.FirstBhmArrival();
        foreach (var (status, body) in new[]
        {
            await api.Post("/risk", new { rid = SampleFacts.FirstRiskRid() }),
            await api.Post("/connection", new { in_rid = SampleFacts.Rid, out_rid = SampleFacts.Out }),
            await api.Get($"/inbound?hub=BHM&at={at}"),
            await api.Get("/services?origin=BHM&dest=EUS&near=2026-10-17T19:55&by=arr&window_min=60"),
        })
        {
            Assert.Equal(503, status);
            Assert.Contains("pmiss_model", body.GetProperty("detail").GetString());
        }

        var (hs, h) = await api.Get("/health");
        Assert.Equal(200, hs);
        Assert.Equal("degraded", h.GetProperty("status").GetString());
        Assert.Contains(h.GetProperty("problems").EnumerateArray(), p => p.GetString()!.Contains("pmiss_model"));
    }

    [Fact]
    public async Task AStaleFeedIsFlaggedWithItsReason()
    {
        using var api = Api.Sample(con => EditMeta(con, "fresh", n => n["last_minute"] = n["last_minute"]!.GetValue<long>() - 180));
        var (_, r) = await api.Post("/risk", new { rid = SampleFacts.FirstRiskRid() });
        var fresh = r.GetProperty("freshness");
        Assert.True(fresh.GetProperty("stale").GetBoolean());
        Assert.Matches(new Regex(@"^no message for 1[89]\d min$"), fresh.GetProperty("stale_reason").GetString());

        var (_, h) = await api.Get("/health");
        Assert.Equal("degraded", h.GetProperty("status").GetString());
        Assert.True(h.GetProperty("stale").GetBoolean());
    }

    [Fact]
    public async Task ALedgerFileThatIsMissingIs503NotACrash()
    {
        using var api = Api.At(Path.Combine(Path.GetTempPath(), "railrisk-no-such-dir"));
        var (status, body) = await api.Get("/health");
        Assert.Equal(503, status);
        Assert.StartsWith("state not ready", body.GetProperty("detail").GetString());
        Assert.Equal(503, (await api.Post("/risk", new { rid = SampleFacts.FirstRiskRid() })).Status);
    }

    [Fact]
    public async Task ALedgerWithNoDataYetSaysSoAndAnswersNothing()
    {
        using var t = new TempLedger();
        using var api = Api.At(Path.GetDirectoryName(t.Path_)!);
        var (status, h) = await api.Get("/health");
        Assert.Equal(200, status);
        Assert.True(h.GetProperty("stale").GetBoolean());
        Assert.Equal("no data ingested yet", h.GetProperty("stale_reason").GetString());
        Assert.Equal(0, h.GetProperty("hours_done").GetInt64());
        Assert.Equal("degraded", h.GetProperty("status").GetString());

        Assert.Equal(404, (await api.Post("/risk", new { rid = "202610010000001" })).Status);
        var (istatus, ibody) = await api.Get("/inbound?hub=BHM");
        Assert.Equal(503, istatus);
        Assert.Equal("no data yet", ibody.GetProperty("detail").GetString());
    }

    [Fact]
    public async Task TheServiceNeverWritesToTheLedger()
    {
        using var api = Api.Sample();
        var dir = Path.GetDirectoryName(SamplePaths.Ledger)!;
        var before = Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(File.ReadAllBytes(SamplePaths.Ledger)));
        await api.Get("/health");
        await api.Post("/risk", new { rid = SampleFacts.FirstRiskRid() });
        await api.Get("/services?origin=BHM&near=2026-10-17T18:15");
        Assert.Equal(before, Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(File.ReadAllBytes(SamplePaths.Ledger))));
        Assert.Equal(new[] { "state.sqlite" }, Directory.GetFiles(dir).Select(Path.GetFileName).ToArray());
    }
}
