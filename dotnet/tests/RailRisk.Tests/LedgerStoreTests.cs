using RailRisk.Api.Ledger;

namespace RailRisk.Tests;

public class LedgerStoreTests
{
    [Fact]
    public void ReadsTheCommittedSampleLedger()
    {
        using var store = new LedgerStore(SamplePaths.Ledger);
        Assert.Equal(1, store.HoursCount());
    }

    [Fact]
    public void ReadsTheFreshClockFromMeta()
    {
        using var store = new LedgerStore(SamplePaths.Ledger);
        using var fresh = store.ReadMeta("fresh");
        Assert.NotNull(fresh);
        Assert.Equal("2026-10-17 19:00:00+00:00", fresh.RootElement.GetProperty("clock").GetString());
    }

    [Fact]
    public void ReturnsNullForAMissingMetaKey()
    {
        using var store = new LedgerStore(SamplePaths.Ledger);
        Assert.Null(store.ReadMeta("no-such-key"));
    }

    [Fact]
    public void ReadsTheRunIdsStampedInTheLedger()
    {
        using var store = new LedgerStore(SamplePaths.Ledger);
        using var prov = store.ReadMeta("provenance");
        Assert.NotNull(prov);
        var runs = prov.RootElement.GetProperty("runs");
        Assert.Equal("1e197857e96a41e8ad5d350d204307ed", runs.GetProperty("arrival_model").GetString());
    }

    [Fact]
    public void RefusesAMissingFile()
    {
        Assert.Throws<FileNotFoundException>(() => new LedgerStore("/nonexistent/state.sqlite"));
    }

    [Fact]
    public void LeavesTheLedgerFileUnchanged()
    {
        var before = Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(File.ReadAllBytes(SamplePaths.Ledger)));
        using (var store = new LedgerStore(SamplePaths.Ledger))
        {
            store.HoursCount();
            store.ReadMeta("fresh")?.Dispose();
        }
        var after = Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(File.ReadAllBytes(SamplePaths.Ledger)));
        Assert.Equal(before, after);
    }
}
