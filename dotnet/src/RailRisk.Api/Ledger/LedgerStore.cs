using System.Text.Json;
using Microsoft.Data.Sqlite;

namespace RailRisk.Api.Ledger;

/// <summary>
/// Read-only access to the replay ledger written by the Python engine. The ledger is a SQLite file
/// with the tables arrival, pair, hours and meta. This class never writes.
/// </summary>
public sealed class LedgerStore : IDisposable
{
    private readonly SqliteConnection _con;

    public LedgerStore(string path)
    {
        if (!File.Exists(path))
        {
            throw new FileNotFoundException($"ledger not found: {path}", path);
        }

        var cs = new SqliteConnectionStringBuilder
        {
            DataSource = path,
            Mode = SqliteOpenMode.ReadOnly,
        }.ToString();
        _con = new SqliteConnection(cs);
        _con.Open();
        using var pragma = _con.CreateCommand();
        pragma.CommandText = "PRAGMA query_only=1";
        pragma.ExecuteNonQuery();
    }

    /// <summary>The JSON document stored under a meta key, or null when the key is absent.</summary>
    public JsonDocument? ReadMeta(string key)
    {
        using var cmd = _con.CreateCommand();
        cmd.CommandText = "select v from meta where k = $k";
        cmd.Parameters.AddWithValue("$k", key);
        return cmd.ExecuteScalar() is string v ? JsonDocument.Parse(v) : null;
    }

    public long HoursCount()
    {
        using var cmd = _con.CreateCommand();
        cmd.CommandText = "select count(*) from hours";
        return (long)cmd.ExecuteScalar()!;
    }

    public void Dispose() => _con.Dispose();
}
