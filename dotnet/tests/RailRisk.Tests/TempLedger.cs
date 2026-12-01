using Microsoft.Data.Sqlite;

namespace RailRisk.Tests;

/// <summary>A throwaway ledger for failure cases, written with the table layout the Python engine uses.</summary>
internal sealed class TempLedger : IDisposable
{
    private readonly string _dir = Path.Combine(Path.GetTempPath(), "railrisk-" + Guid.NewGuid().ToString("N"));

    public string Path_ { get; }

    public TempLedger(params string[] statements)
    {
        Directory.CreateDirectory(_dir);
        Path_ = Path.Combine(_dir, "state.sqlite");
        using var con = new SqliteConnection($"Data Source={Path_}");
        con.Open();
        foreach (var sql in new[]
        {
            "create table meta (k text primary key, v text)",
            "create table hours (h text primary key)",
        }.Concat(statements))
        {
            using var cmd = con.CreateCommand();
            cmd.CommandText = sql;
            cmd.ExecuteNonQuery();
        }
    }

    public void Dispose()
    {
        SqliteConnection.ClearAllPools();
        Directory.Delete(_dir, true);
    }
}
