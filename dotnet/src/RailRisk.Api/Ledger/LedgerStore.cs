using System.Text.Json;
using Microsoft.Data.Sqlite;

namespace RailRisk.Api.Ledger;

/// <summary>
/// Read-only access to the replay ledger written by the Python engine. The ledger is a SQLite file
/// with the tables arrival, pair, hours and meta. This class never writes. The queries are the same
/// SQL as src/rail_risk/serving/state.py.
/// </summary>
public sealed class LedgerStore : IDisposable
{
    private readonly SqliteConnection _con;
    private readonly Dictionary<string, HashSet<string>> _columns = new();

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

    public bool HasTable(string table) => Columns(table).Count > 0;

    private HashSet<string> Columns(string table)
    {
        if (_columns.TryGetValue(table, out var known))
        {
            return known;
        }

        var cols = new HashSet<string>(StringComparer.Ordinal);
        using var cmd = _con.CreateCommand();
        cmd.CommandText = $"select name from pragma_table_info('{table}')";
        using var r = cmd.ExecuteReader();
        while (r.Read())
        {
            cols.Add(r.GetString(0));
        }

        _columns[table] = cols;
        return cols;
    }

    /// <summary>The small freshness summary the replay writes with each hour, or null.</summary>
    public FreshRecord? LoadFresh()
    {
        using var doc = ReadMeta("fresh");
        if (doc is null)
        {
            return null;
        }

        var root = doc.RootElement;
        long? last = root.TryGetProperty("last_minute", out var lm) && lm.ValueKind == JsonValueKind.Number
            ? lm.GetInt64()
            : null;
        return new FreshRecord(root.GetProperty("clock").GetString()!, last);
    }

    /// <summary>All snapshots of one service, oldest first. Empty when the table or rid is absent.</summary>
    public List<ArrivalRow> Risk(string rid)
    {
        var rows = new List<ArrivalRow>();
        if (!HasTable("arrival"))
        {
            return rows;
        }

        var hasFallback = Columns("arrival").Contains("fallback_w");
        using var cmd = _con.CreateCommand();
        cmd.CommandText = "select * from arrival where rid = $rid order by snap_time, rowid";
        cmd.Parameters.AddWithValue("$rid", rid);
        using var r = cmd.ExecuteReader();
        while (r.Read())
        {
            rows.Add(new ArrivalRow(
                Rid: Str(r, "rid")!,
                Route: Str(r, "route")!,
                HorizonMin: r.GetInt64(r.GetOrdinal("horizon_min")),
                SnapTime: Str(r, "snap_time")!,
                PtArr: Str(r, "pt_arr"),
                Point: Dbl(r, "point"),
                FinalLo: Dbl(r, "final_lo"),
                FinalHi: Dbl(r, "final_hi"),
                PLateFinal: Dbl(r, "p_late_final"),
                Stale: Flag(r, "stale"),
                StaleReason: Str(r, "stale_reason"),
                FallbackW: hasFallback ? Dbl(r, "fallback_w") ?? double.NaN : 0.0));
        }

        return rows;
    }

    /// <summary>All snapshots of one inbound and outbound pair, oldest first.</summary>
    public List<PairRow> Pair(string inRid, string outRid)
    {
        var rows = new List<PairRow>();
        if (!HasTable("pair"))
        {
            return rows;
        }

        using var cmd = _con.CreateCommand();
        cmd.CommandText = "select * from pair where in_rid = $i and out_rid = $o order by snap_time, rowid";
        cmd.Parameters.AddWithValue("$i", inRid);
        cmd.Parameters.AddWithValue("$o", outRid);
        using var r = cmd.ExecuteReader();
        var hasFallback = Columns("pair").Contains("fallback_w");
        while (r.Read())
        {
            rows.Add(ReadPair(r, hasFallback));
        }

        return rows;
    }

    private static PairRow ReadPair(SqliteDataReader r, bool hasFallback) => new(
        Hub: Str(r, "hub")!,
        InRid: Str(r, "in_rid")!,
        OutRid: Str(r, "out_rid")!,
        InToc: Str(r, "in_toc"),
        OutToc: Str(r, "out_toc"),
        HorizonMin: r.GetInt64(r.GetOrdinal("horizon_min")),
        SnapTime: Str(r, "snap_time")!,
        PlanArrIn: Str(r, "plan_arr_in"),
        PlanDepOut: Str(r, "plan_dep_out"),
        SlackMin: Dbl(r, "slack_min"),
        MctMin: Dbl(r, "mct_min"),
        Nya: Lng(r, "nya"),
        PFinal: Dbl(r, "p_final"),
        Stale: Flag(r, "stale"),
        StaleReason: Str(r, "stale_reason"),
        FallbackW: hasFallback ? Dbl(r, "fallback_w") ?? double.NaN : 0.0);

    /// <summary>
    /// Per inbound service in the window: planned arrival, number of scored rows and the latest
    /// row's probability and stale flag. Same two queries as state.py, then the same left merge.
    /// </summary>
    public List<InboundSummaryRow> InboundSummary(string hub, string start, string end, int limit)
    {
        var head = new List<(string InRid, string? Plan, long N)>();
        if (!HasTable("pair"))
        {
            return [];
        }

        using (var cmd = _con.CreateCommand())
        {
            cmd.CommandText =
                "select in_rid, plan_arr_in, count(*) as n, max(snap_time) as last_t from pair " +
                "where hub = $h and plan_arr_in >= $s and plan_arr_in < $e " +
                "group by in_rid, plan_arr_in order by plan_arr_in limit $l";
            cmd.Parameters.AddWithValue("$h", hub);
            cmd.Parameters.AddWithValue("$s", start);
            cmd.Parameters.AddWithValue("$e", end);
            cmd.Parameters.AddWithValue("$l", limit);
            using var r = cmd.ExecuteReader();
            while (r.Read())
            {
                head.Add((r.GetString(0), r.IsDBNull(1) ? null : r.GetString(1), r.GetInt64(2)));
            }
        }

        if (head.Count == 0)
        {
            return [];
        }

        // The latest row per inbound: rows come in snap_time order, a stable sort, so the last row
        // of each in_rid wins. pandas sort_values is not stable for equal times, so a tie between
        // two outbound services with the same snap_time is the one place this can differ.
        var latest = new Dictionary<string, (double? P, bool? Stale)>();
        using (var cmd = _con.CreateCommand())
        {
            var marks = string.Join(",", head.Select((_, i) => $"$r{i}"));
            cmd.CommandText =
                "select in_rid, snap_time, p_final, stale from pair where hub = $h " +
                $"and in_rid in ({marks}) and plan_arr_in >= $s and plan_arr_in < $e " +
                "order by snap_time, rowid";
            cmd.Parameters.AddWithValue("$h", hub);
            for (var i = 0; i < head.Count; i++)
            {
                cmd.Parameters.AddWithValue($"$r{i}", head[i].InRid);
            }

            cmd.Parameters.AddWithValue("$s", start);
            cmd.Parameters.AddWithValue("$e", end);
            using var r = cmd.ExecuteReader();
            while (r.Read())
            {
                latest[r.GetString(0)] = (
                    r.IsDBNull(2) ? null : r.GetDouble(2),
                    r.IsDBNull(3) ? null : r.GetInt64(3) != 0);
            }
        }

        return head
            .Select(h => latest.TryGetValue(h.InRid, out var l)
                ? new InboundSummaryRow(h.InRid, h.Plan, h.N, l.P, l.Stale)
                : new InboundSummaryRow(h.InRid, h.Plan, h.N, null, null))
            .ToList();
    }

    /// <summary>Rows of a two column query, used by the service table.</summary>
    internal List<string?[]> Query(string sql, int width)
    {
        var rows = new List<string?[]>();
        using var cmd = _con.CreateCommand();
        cmd.CommandText = sql;
        using var r = cmd.ExecuteReader();
        while (r.Read())
        {
            var row = new string?[width];
            for (var i = 0; i < width; i++)
            {
                row[i] = r.IsDBNull(i) ? null : Convert.ToString(r.GetValue(i), System.Globalization.CultureInfo.InvariantCulture);
            }

            rows.Add(row);
        }

        return rows;
    }

    private static string? Str(SqliteDataReader r, string col)
    {
        var i = r.GetOrdinal(col);
        return r.IsDBNull(i) ? null : r.GetString(i);
    }

    private static double? Dbl(SqliteDataReader r, string col)
    {
        var i = r.GetOrdinal(col);
        return r.IsDBNull(i) ? null : r.GetDouble(i);
    }

    private static long? Lng(SqliteDataReader r, string col)
    {
        var i = r.GetOrdinal(col);
        return r.IsDBNull(i) ? null : r.GetInt64(i);
    }

    // pandas reads a NULL integer as NaN and bool(NaN) is true, so a missing flag reads as stale.
    private static bool Flag(SqliteDataReader r, string col)
    {
        var i = r.GetOrdinal(col);
        return r.IsDBNull(i) || r.GetInt64(i) != 0;
    }

    public void Dispose() => _con.Dispose();
}
