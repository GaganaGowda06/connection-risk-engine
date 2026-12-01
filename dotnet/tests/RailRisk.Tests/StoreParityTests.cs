using System.Text.Json;
using RailRisk.Api.Ledger;

namespace RailRisk.Tests;

/// <summary>The C# store returns what the Python store returns on the committed sample ledger.</summary>
public class StoreParityTests
{
    private static LedgerStore Open() => new(SamplePaths.Ledger);

    private static void AssertSame(object ours, JsonElement theirs)
    {
        var diff = JsonCompare.FirstDifference(Fixtures.ToElement(ours), theirs);
        Assert.True(diff is null, diff);
    }

    private static int Flag(bool b) => b ? 1 : 0;

    [Fact]
    public void RiskRowsMatchPython()
    {
        using var store = Open();
        var risk = Fixtures.Root.GetProperty("risk");
        Assert.NotEmpty(risk.EnumerateObject());
        foreach (var rid in risk.EnumerateObject())
        {
            var ours = store.Risk(rid.Name).Select(r => new Dictionary<string, object?>
            {
                ["horizon_min"] = r.HorizonMin, ["snap_time"] = r.SnapTime, ["route"] = r.Route,
                ["point"] = r.Point, ["final_lo"] = r.FinalLo, ["final_hi"] = r.FinalHi,
                ["p_late_final"] = r.PLateFinal, ["stale"] = Flag(r.Stale),
                ["stale_reason"] = r.StaleReason, ["pt_arr"] = r.PtArr,
            }).ToList();
            AssertSame(ours, rid.Value);
        }
    }

    [Fact]
    public void ATieOnSnapshotTimeKeepsTheOrderPythonReturned()
    {
        // 202610176701366 sits on two routes at one snapshot time, the one tie in the sample.
        using var store = Open();
        var rows = store.Risk("202610176701366");
        Assert.Equal(2, rows.Count);
        Assert.Equal(rows[0].SnapTime, rows[1].SnapTime);
        var py = Fixtures.Root.GetProperty("risk").GetProperty("202610176701366");
        Assert.Equal(py[0].GetProperty("route").GetString(), rows[0].Route);
        Assert.Equal(py[1].GetProperty("route").GetString(), rows[1].Route);
    }

    [Fact]
    public void PairRowsMatchPython()
    {
        using var store = Open();
        var pair = Fixtures.Root.GetProperty("pair");
        Assert.NotEmpty(pair.EnumerateObject());
        foreach (var p in pair.EnumerateObject())
        {
            var ids = p.Name.Split('|');
            var ours = store.Pair(ids[0], ids[1]).Select(r => new Dictionary<string, object?>
            {
                ["hub"] = r.Hub, ["in_rid"] = r.InRid, ["out_rid"] = r.OutRid, ["in_toc"] = r.InToc,
                ["out_toc"] = r.OutToc, ["horizon_min"] = r.HorizonMin, ["snap_time"] = r.SnapTime,
                ["plan_arr_in"] = r.PlanArrIn, ["plan_dep_out"] = r.PlanDepOut,
                ["slack_min"] = r.SlackMin, ["mct_min"] = r.MctMin, ["nya"] = r.Nya,
                ["p_final"] = r.PFinal, ["stale"] = Flag(r.Stale), ["stale_reason"] = r.StaleReason,
            }).ToList();
            AssertSame(ours, p.Value);
        }
    }

    [Fact]
    public void FallbackWeightIsZeroWhenTheColumnIsAbsent()
    {
        using var store = Open();
        var rid = Fixtures.Root.GetProperty("risk").EnumerateObject().First().Name;
        Assert.All(store.Risk(rid), r => Assert.Equal(0.0, r.FallbackW));
    }

    [Fact]
    public void UnknownServiceAndPairAreEmpty()
    {
        using var store = Open();
        Assert.Empty(store.Risk("999999999999999"));
        Assert.Empty(store.Pair("999999999999999", "999999999999998"));
    }

    [Fact]
    public void InboundSummaryMatchesPython()
    {
        using var store = Open();
        foreach (var w in Fixtures.Root.GetProperty("inbound").EnumerateArray())
        {
            var rows = store.InboundSummary(
                w.GetProperty("hub").GetString()!, w.GetProperty("start").GetString()!,
                w.GetProperty("end").GetString()!, w.GetProperty("limit").GetInt32());
            var ours = rows.Select(r => new Dictionary<string, object?>
            {
                ["in_rid"] = r.InRid, ["plan_arr_in"] = r.PlanArrIn, ["n"] = r.N, ["p_final"] = r.PFinal,
                ["stale"] = r.Stale is bool b ? Flag(b) : null,
            }).ToList();
            Assert.NotEmpty(ours);
            AssertSame(ours, w.GetProperty("rows"));
        }
    }

    [Fact]
    public void InboundSummaryHonoursTheLimit()
    {
        using var store = Open();
        var w = Fixtures.Root.GetProperty("inbound")[0];
        var rows = store.InboundSummary(w.GetProperty("hub").GetString()!, w.GetProperty("start").GetString()!, w.GetProperty("end").GetString()!, 3);
        Assert.Equal(3, rows.Count);
    }

    private static object Shape(ServiceRow r) => new Dictionary<string, object?>
    {
        ["rid"] = r.Rid, ["toc"] = r.Toc, ["origin"] = r.Origin, ["dest"] = r.Dest,
        ["sched_dep"] = r.SchedDep, ["sched_arr"] = r.SchedArr, ["has_risk"] = r.HasRisk,
    };

    [Fact]
    public void ServiceTableMatchesPython()
    {
        using var store = Open();
        var table = ServiceTable.Derive(store);
        Assert.True(table.Count > 100);
        AssertSame(table.Select(Shape).ToList(), Fixtures.Root.GetProperty("service_table"));
    }

    [Fact]
    public void ServiceTocMatchesPython()
    {
        using var store = Open();
        var table = ServiceTable.Derive(store);
        foreach (var kv in Fixtures.Root.GetProperty("toc").EnumerateObject())
        {
            Assert.Equal(kv.Value.GetString(), ServiceTable.Toc(table, kv.Name));
        }
    }

    [Fact]
    public void ServiceSearchMatchesPython()
    {
        using var store = Open();
        var table = ServiceTable.Derive(store);
        foreach (var s in Fixtures.Root.GetProperty("services").EnumerateArray())
        {
            var q = s.GetProperty("query");
            string? Opt(string k) => q.GetProperty(k).ValueKind == JsonValueKind.Null ? null : q.GetProperty(k).GetString();
            var rows = ServiceTable.Find(table, Opt("origin"), Opt("dest"), q.GetProperty("near").GetString()!,
                q.GetProperty("window_min").GetInt32(), q.GetProperty("by").GetString()!, q.GetProperty("limit").GetInt32());
            AssertSame(rows.Select(Shape).ToList(), s.GetProperty("rows"));
        }
    }

    [Fact]
    public void ServiceSearchWithNothingNearIsEmpty()
    {
        using var store = Open();
        var table = ServiceTable.Derive(store);
        Assert.Empty(ServiceTable.Find(table, "BHM", "EUS", "2030-01-01T00:00", 20, "arr", 10));
    }
}
