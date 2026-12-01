using RailRisk.Api;
using RailRisk.Api.Ledger;

namespace RailRisk.Tests;

public class FreshnessTests
{
    [Fact]
    public void SampleFreshnessMatchesPython()
    {
        using var store = new LedgerStore(SamplePaths.Ledger);
        var f = Freshness.Compute(store, Fixtures.FlagMin);
        var ours = Fixtures.ToElement(new Dictionary<string, object?>
        {
            ["data_as_of"] = f.DataAsOf, ["feed_age_min"] = f.FeedAgeMin, ["stale"] = f.Stale,
            ["stale_reason"] = f.StaleReason, ["hours_done"] = f.HoursDone,
        });
        var diff = JsonCompare.FirstDifference(ours, Fixtures.Root.GetProperty("freshness"));
        Assert.True(diff is null, diff);
    }

    private static string FreshRow(string clock, long? last) =>
        "insert into meta values ('fresh', '{\"clock\": \"" + clock + "\", \"last_minute\": " + (last?.ToString() ?? "null") + "}')";

    [Fact]
    public void SilenceAboveTheThresholdIsStaleWithAReason()
    {
        var clock = DateTimeOffset.Parse("2026-10-17 19:00:00+00:00");
        var clockMin = clock.ToUnixTimeSeconds() / 60;
        using var t = new TempLedger(FreshRow("2026-10-17 19:00:00+00:00", clockMin - 59));
        using var store = new LedgerStore(t.Path_);
        var f = Freshness.Compute(store, 12.0);
        Assert.True(f.Stale);
        Assert.Equal(59.0, f.FeedAgeMin);
        Assert.Equal("no message for 59 min", f.StaleReason);
    }

    [Fact]
    public void SilenceAtTheThresholdIsNotStale()
    {
        var clockMin = DateTimeOffset.Parse("2026-10-17 19:00:00+00:00").ToUnixTimeSeconds() / 60;
        using var t = new TempLedger(FreshRow("2026-10-17 19:00:00+00:00", clockMin - 12));
        using var store = new LedgerStore(t.Path_);
        var f = Freshness.Compute(store, 12.0);
        Assert.False(f.Stale);
        Assert.Equal("", f.StaleReason);
    }

    [Fact]
    public void NoMessageAtAllIsStale()
    {
        using var t = new TempLedger(FreshRow("2026-10-17 19:00:00+00:00", null));
        using var store = new LedgerStore(t.Path_);
        var f = Freshness.Compute(store, 12.0);
        Assert.True(f.Stale);
        Assert.Equal(1e6, f.FeedAgeMin);
    }

    [Fact]
    public void AnEmptyLedgerSaysNoDataYet()
    {
        using var t = new TempLedger();
        using var store = new LedgerStore(t.Path_);
        var f = Freshness.Compute(store, 12.0);
        Assert.True(f.Stale);
        Assert.Null(f.DataAsOf);
        Assert.Equal("no data ingested yet", f.StaleReason);
        Assert.Equal(0, f.HoursDone);
    }

    [Fact]
    public void TheGuardFileGivesTheSameThresholdAsPython()
    {
        var dir = new DirectoryInfo(AppContext.BaseDirectory);
        while (dir is not null && !File.Exists(Path.Combine(dir.FullName, "reports", "serving", "guard_v2.json")))
        {
            dir = dir.Parent;
        }

        Assert.NotNull(dir);
        Assert.Equal(Fixtures.FlagMin, GuardConfig.LoadFlagMin(Path.Combine(dir.FullName, "reports", "serving", "guard_v2.json")));
    }

    [Fact]
    public void AMissingGuardFileFallsBackToTheDefault()
    {
        Assert.Equal(GuardConfig.DefaultFlagMin, GuardConfig.LoadFlagMin("/nonexistent/guard.json"));
    }
}
