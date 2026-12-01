using RailRisk.Api.Ledger;

namespace RailRisk.Api.Http;

/// <summary>
/// What every handler shares: where the ledger is, the freshness threshold, when the process
/// started, and the derived service table, which is rebuilt only when the ledger clock moves
/// (the same one-entry cache as state.py).
/// </summary>
public sealed class ServiceContext
{
    private readonly object _lock = new();
    private (string Path, string Key)? _cacheKey;
    private List<ServiceRow>? _table;

    public ServiceContext(string stateDir, double flagMin)
    {
        LedgerPath = Path.Combine(stateDir, "state.sqlite");
        FlagMin = flagMin;
    }

    public string LedgerPath { get; }

    public double FlagMin { get; }

    public DateTimeOffset Started { get; } = DateTimeOffset.UtcNow;

    public LedgerStore Open() => new(LedgerPath);

    public List<ServiceRow> ServiceTableFor(LedgerStore store, string key)
    {
        lock (_lock)
        {
            if (_table is null || _cacheKey != (LedgerPath, key))
            {
                _table = ServiceTable.Derive(store);
                _cacheKey = (LedgerPath, key);
            }

            return _table;
        }
    }
}
