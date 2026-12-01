using System.Text.Json;

namespace RailRisk.Tests;

/// <summary>The five endpoints on the committed sample ledger: answers, empty results and bad requests.</summary>
public class EndpointTests : IDisposable
{
    private readonly Api _api = Api.Sample();

    public void Dispose() => _api.Dispose();

    [Fact]
    public async Task HealthReportsTheLedgerAsOkWithItsProvenance()
    {
        var (status, h) = await _api.Get("/health");
        Assert.Equal(200, status);
        Assert.Equal("ok", h.GetProperty("status").GetString());
        Assert.Equal(0, h.GetProperty("problems").GetArrayLength());
        Assert.Equal("2026-10-17 19:00:00+00:00", h.GetProperty("data_as_of").GetString());
        Assert.Equal(1, h.GetProperty("hours_done").GetInt64());
        Assert.True(h.GetProperty("provenance").GetProperty("checks").GetProperty("ledger_runs_match_service").GetBoolean());
    }

    [Fact]
    public async Task RiskAnswersAServiceWithItsSnapshotsAndLatest()
    {
        var (status, r) = await _api.Post("/risk", new { rid = SampleFacts.FirstRiskRid() });
        Assert.Equal(200, status);
        var snaps = r.GetProperty("snapshots");
        Assert.True(snaps.GetArrayLength() >= 1);
        var latest = r.GetProperty("latest");
        Assert.Null(JsonCompare.FirstDifference(latest, snaps[snaps.GetArrayLength() - 1]));
        Assert.Equal(2, latest.GetProperty("range80_min").GetArrayLength());
        Assert.StartsWith("2026-10-17", latest.GetProperty("sched_arr").GetString());
        Assert.True(r.TryGetProperty("toc", out _));
    }

    [Fact]
    public async Task ConnectionAnswersAPairWithOperatorsAndScheduledTimes()
    {
        var (status, r) = await _api.Post("/connection", new { in_rid = SampleFacts.Rid, out_rid = SampleFacts.Out });
        Assert.Equal(200, status);
        var latest = r.GetProperty("latest");
        foreach (var f in new[] { "in_toc", "out_toc", "sched_arr_in", "sched_dep_out" })
        {
            Assert.False(string.IsNullOrEmpty(latest.GetProperty(f).GetString()), f);
        }

        Assert.Equal(JsonValueKind.Number, latest.GetProperty("p_miss").ValueKind);
    }

    [Fact]
    public async Task InboundListsServicesAtAHubForAClock()
    {
        var (status, r) = await _api.Get($"/inbound?hub=BHM&at={SampleFacts.FirstBhmArrival()}");
        Assert.Equal(200, status);
        Assert.Equal("BHM", r.GetProperty("hub").GetString());
        Assert.True(r.GetProperty("arrivals").GetArrayLength() > 0);
    }

    [Fact]
    public async Task InboundHonoursTheLimit()
    {
        var (_, r) = await _api.Get($"/inbound?hub=BHM&limit=2&at={SampleFacts.FirstBhmArrival()}");
        Assert.Equal(2, r.GetProperty("arrivals").GetArrayLength());
    }

    [Fact]
    public async Task InboundWithNothingInTheWindowIsAnEmptyList()
    {
        var (status, r) = await _api.Get("/inbound?hub=BHM&at=2030-01-01T00:00");
        Assert.Equal(200, status);
        Assert.Equal(0, r.GetProperty("arrivals").GetArrayLength());
        Assert.True(r.TryGetProperty("provenance", out _));
    }

    [Fact]
    public async Task ServicesFindsATrainFromOriginDestinationAndTime()
    {
        var (status, r) = await _api.Get("/services?origin=BHM&dest=EUS&near=2026-10-17T19:55&by=arr&window_min=60");
        Assert.Equal(200, status);
        var rows = r.GetProperty("services");
        Assert.True(rows.GetArrayLength() > 0);
        foreach (var x in rows.EnumerateArray())
        {
            Assert.Equal("BHM", x.GetProperty("origin").GetString());
            Assert.Equal("EUS", x.GetProperty("dest").GetString());
        }

        var top = rows[0];
        var (_, k) = await _api.Post("/risk", new { rid = top.GetProperty("rid").GetString() });
        Assert.Equal(top.GetProperty("sched_arr").GetString(), k.GetProperty("latest").GetProperty("sched_arr").GetString());
    }

    [Fact]
    public async Task ServicesUpperCasesTheCodesAndEchoesTheQuery()
    {
        var (_, r) = await _api.Get("/services?origin=bhm&near=2026-10-17%2018:15&window_min=30");
        var q = r.GetProperty("query");
        Assert.Equal("BHM", q.GetProperty("origin").GetString());
        Assert.Equal(JsonValueKind.Null, q.GetProperty("dest").ValueKind);
        Assert.Equal("2026-10-17T18:15", q.GetProperty("near").GetString());
        Assert.Equal("dep", q.GetProperty("by").GetString());
    }

    [Fact]
    public async Task ServicesByDepartureHasNullsWhereTheLedgerNeverSawAValue()
    {
        var (_, r) = await _api.Get("/services?origin=BHM&near=2026-10-17T18:15&window_min=30");
        var rows = r.GetProperty("services").EnumerateArray().ToList();
        Assert.NotEmpty(rows);
        Assert.All(rows, x => Assert.False(string.IsNullOrEmpty(x.GetProperty("sched_dep").GetString())));
        var unknownDest = rows.Where(x => x.GetProperty("dest").ValueKind == JsonValueKind.Null).ToList();
        Assert.NotEmpty(unknownDest);
        Assert.All(unknownDest, x => Assert.Equal(JsonValueKind.Null, x.GetProperty("sched_arr").ValueKind));
    }

    [Fact]
    public async Task ServicesWithNothingMatchingIsAnEmptyList()
    {
        var (status, r) = await _api.Get("/services?origin=ZZZ&near=2026-10-17T18:15");
        Assert.Equal(200, status);
        Assert.Equal(0, r.GetProperty("services").GetArrayLength());
        Assert.NotNull(r.GetProperty("freshness").GetProperty("data_as_of").GetString());
    }

    [Fact]
    public async Task AnUnknownServiceIsA404()
    {
        var (status, body) = await _api.Post("/risk", new { rid = "202610010000001" });
        Assert.Equal(404, status);
        Assert.Equal("no snapshot for this service yet", body.GetProperty("detail").GetString());
    }

    [Fact]
    public async Task AnUnknownPairIsA404()
    {
        var (status, body) = await _api.Post("/connection", new { in_rid = "202610010000001", out_rid = "202610010000002" });
        Assert.Equal(404, status);
        Assert.Equal("no scored connection for this pair yet", body.GetProperty("detail").GetString());
    }

    public static TheoryData<string, string> BadBodies => new()
    {
        { "/risk", "{\"rid\": \"not-a-rid\"}" },
        { "/risk", "{\"rid\": 202610158700587}" },
        { "/risk", "{}" },
        { "/risk", "[]" },
        { "/risk", "not json" },
        { "/risk", "{\"rid\": \"202610158700587\\n\"}" },
        { "/connection", "{\"in_rid\": \"1\", \"out_rid\": \"2\"}" },
        { "/connection", "{\"in_rid\": \"202610176700683\"}" },
    };

    [Theory]
    [MemberData(nameof(BadBodies))]
    public async Task MalformedBodiesAre422(string path, string json)
    {
        var (status, body) = await _api.PostRaw(path, json);
        Assert.Equal(422, status);
        Assert.Equal(JsonValueKind.Array, body.GetProperty("detail").ValueKind);
    }

    [Theory]
    [InlineData("/inbound?hub=XYZ")]
    [InlineData("/inbound")]
    [InlineData("/inbound?hub=BHM&limit=0")]
    [InlineData("/inbound?hub=BHM&limit=501")]
    [InlineData("/inbound?hub=BHM&limit=x")]
    [InlineData("/inbound?hub=BHM&at=yesterday")]
    [InlineData("/services?near=2026-10-17T18:15")]
    [InlineData("/services?origin=BHM")]
    [InlineData("/services?origin=BHMX&near=2026-10-17T18:15")]
    [InlineData("/services?origin=BHM&near=2026-10-17T18:15&by=x")]
    [InlineData("/services?origin=BHM&near=2026-10-17T18:15&window_min=0")]
    [InlineData("/services?origin=BHM&near=2026-10-17T18:15&window_min=181")]
    [InlineData("/services?origin=BHM&near=2026-10-17T18:15&limit=51")]
    public async Task MalformedQueriesAre422(string url)
    {
        var (status, _) = await _api.Get(url);
        Assert.Equal(422, status);
    }

    [Fact]
    public async Task ServicesNeedsAnOriginOrADestination()
    {
        var (status, body) = await _api.Get("/services?near=2026-10-17T18:15");
        Assert.Equal(422, status);
        Assert.Contains("origin, dest or both", body.GetProperty("detail").ToString());
    }

    [Fact]
    public async Task TheWrongMethodIs405()
    {
        var res = await _api.Client.GetAsync("/risk");
        Assert.Equal(System.Net.HttpStatusCode.MethodNotAllowed, res.StatusCode);
    }
}
