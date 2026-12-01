using System.Text.Json;
using System.Text.Json.Nodes;
using RailRisk.Api;
using RailRisk.Api.Ledger;
using RailRisk.Api.Provenance;

namespace RailRisk.Tests;

/// <summary>The provenance maps and the ledger check equal what the Python service builds.</summary>
public class ProvenanceParityTests
{
    [Theory]
    [InlineData("health")]
    [InlineData("risk")]
    [InlineData("connection")]
    [InlineData("services")]
    [InlineData("inbound")]
    public void BlockMatchesPython(string endpoint)
    {
        using var store = new LedgerStore(SamplePaths.Ledger);
        var block = ProvenanceBlock.Block(endpoint, ProvenanceBlock.Check(store), Fixtures.Clock, Fixtures.FlagMin);
        var ours = JsonSerializer.SerializeToElement(block);
        var diff = JsonCompare.FirstDifference(ours, Fixtures.Root.GetProperty("provenance").GetProperty(endpoint));
        Assert.True(diff is null, diff);
    }

    [Fact]
    public void CheckMatchesPython()
    {
        using var store = new LedgerStore(SamplePaths.Ledger);
        var chk = ProvenanceBlock.Check(store);
        var py = Fixtures.Root.GetProperty("check");
        Assert.Equal(py.GetProperty("runs_match").GetBoolean(), chk.RunsMatch);
        Assert.Equal(py.GetProperty("runs_note").GetString(), chk.RunsNote);
        Assert.Equal(py.GetProperty("mct_problem").GetString(), chk.MctProblem);
        Assert.Empty(chk.RunProblems);
        var diff = JsonCompare.FirstDifference(JsonSerializer.SerializeToElement(chk.Mct), py.GetProperty("mct"));
        Assert.True(diff is null, diff);
    }

    [Fact]
    public void EveryNumericFieldInARiskSnapshotHasAnEntry()
    {
        var keys = ProvenanceMaps.FieldsFor("risk").Select(k => k.Key).ToHashSet();
        foreach (var f in new[] { "point_min", "range80_min", "p_delay_15", "sched_arr", "fallback_weight" })
        {
            Assert.Contains($"snapshots[].{f}", keys);
            Assert.Contains($"latest.{f}", keys);
        }
    }

    [Fact]
    public void UnknownEndpointThrows()
    {
        Assert.Throws<KeyNotFoundException>(() => ProvenanceMaps.FieldsFor("nope"));
    }

    private static string Stamp(string arrival = Artifacts.ArrivalRun, bool withMct = true) =>
        "insert into meta values ('provenance', '" +
        new JsonObject
        {
            ["runs"] = new JsonObject
            {
                ["arrival_model"] = arrival,
                ["arrival_calibration"] = Artifacts.CalibrationRun,
                ["pmiss_model"] = Artifacts.PmissRun,
                ["adaptive_gamma"] = Artifacts.AdaptiveGamma,
            },
            ["mct"] = withMct ? new JsonObject { ["file"] = "RJTTF995.ZIP" } : null,
        }.ToJsonString() + "')";

    [Fact]
    public void ARunMismatchIsReported()
    {
        using var t = new TempLedger(Stamp(arrival: "deadbeef"));
        using var store = new LedgerStore(t.Path_);
        var chk = ProvenanceBlock.Check(store);
        Assert.False(chk.RunsMatch);
        Assert.Equal("ledger scored by different runs: arrival_model", chk.RunsNote);
        Assert.Single(chk.RunProblems);
    }

    [Fact]
    public void ALedgerWithNoStampSaysSo()
    {
        using var t = new TempLedger();
        using var store = new LedgerStore(t.Path_);
        var chk = ProvenanceBlock.Check(store);
        Assert.Null(chk.RunsMatch);
        Assert.Equal("the ledger does not record the runs that scored it", chk.RunsNote);
        Assert.Equal("no MCT source: not in the ledger and no data/ref/mct.csv", chk.MctProblem);
        Assert.Null(chk.Mct);
        Assert.Empty(chk.RunProblems);
    }

    [Fact]
    public void AStampWithoutAnMctSourceReportsTheProblem()
    {
        using var t = new TempLedger(Stamp(withMct: false));
        using var store = new LedgerStore(t.Path_);
        var chk = ProvenanceBlock.Check(store);
        Assert.True(chk.RunsMatch);
        Assert.NotEqual("", chk.MctProblem);
        var s = ProvenanceBlock.Sources("connection", chk, null, 12.0);
        Assert.NotNull(s["mct"]!["missing"]);
    }
}
