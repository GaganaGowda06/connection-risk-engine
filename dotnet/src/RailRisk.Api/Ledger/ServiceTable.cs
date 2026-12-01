using System.Globalization;

namespace RailRisk.Api.Ledger;

/// <summary>
/// Who runs which train, derived from rows already in the ledger. A port of
/// SqliteStore._derive_services, service_toc and services in state.py. Times and operator come only
/// from ledger columns; a value the ledger never saw is null.
/// </summary>
public static class ServiceTable
{
    public static List<ServiceRow> Derive(LedgerStore store)
    {
        var hasA = store.HasTable("arrival");
        var hasP = store.HasTable("pair");

        // order by is explicit: the Python queries rely on the order of a SQLite group by.
        var arr = hasA
            ? store.Query("select rid, route, max(pt_arr) from arrival group by rid, route order by rid, route", 3)
            : [];
        var dep = hasP
            ? store.Query("select out_rid, hub, min(plan_dep_out), max(out_toc) from pair group by out_rid, hub order by out_rid, hub", 4)
            : [];
        var inn = hasP
            ? store.Query("select in_rid, hub, min(plan_arr_in), max(in_toc) from pair group by in_rid, hub order by in_rid, hub", 4)
            : [];

        // first operator seen per rid, departures before arrivals, nulls skipped
        var toc = new Dictionary<string, string>();
        foreach (var d in dep.Where(d => d[3] is not null))
        {
            toc.TryAdd(d[0]!, d[3]!);
        }

        foreach (var i in inn.Where(i => i[3] is not null))
        {
            toc.TryAdd(i[0]!, i[3]!);
        }

        var riskRids = arr.Select(a => a[0]!).ToHashSet(StringComparer.Ordinal);
        var depAt = dep.ToDictionary(d => (d[0]!, d[1]!), d => d[2]);
        var rows = new List<ServiceRow>();
        var seenDep = new HashSet<(string, string)>();
        var seenArr = new HashSet<(string, string)>();

        foreach (var a in arr)
        {
            var parts = a[1]!.Split('-');
            var o = parts[0].ToUpperInvariant();
            var d = parts[1].ToUpperInvariant();
            rows.Add(new ServiceRow(a[0]!, toc.GetValueOrDefault(a[0]!), o, d, depAt.GetValueOrDefault((a[0]!, o)), a[2], true));
            seenDep.Add((a[0]!, o));
            seenArr.Add((a[0]!, d));
        }

        // departures from a hub whose destination the ledger does not know
        foreach (var d in dep.Where(d => !seenDep.Contains((d[0]!, d[1]!))))
        {
            rows.Add(new ServiceRow(d[0]!, d[3], d[1], null, d[2], null, riskRids.Contains(d[0]!)));
        }

        // arrivals at a hub whose origin the ledger does not know
        foreach (var i in inn.Where(i => !seenArr.Contains((i[0]!, i[1]!))))
        {
            rows.Add(new ServiceRow(i[0]!, i[3], null, i[1], null, i[2], riskRids.Contains(i[0]!)));
        }

        return rows;
    }

    /// <summary>The operator of a service, or null when the ledger holds none.</summary>
    public static string? Toc(IEnumerable<ServiceRow> table, string rid) =>
        table.Where(r => r.Rid == rid && r.Toc is not null).Select(r => r.Toc).FirstOrDefault();

    /// <summary>
    /// Services near a time, by scheduled departure ("dep") or arrival ("arr"). Sorted by the gap in
    /// minutes then rid, a service with no time for the chosen side is not listed.
    /// </summary>
    public static List<ServiceRow> Find(
        IEnumerable<ServiceRow> table, string? origin, string? dest, string near, int windowMin, string by, int limit)
    {
        var nearAt = Parse(near);
        var hits = new List<(double Gap, ServiceRow Row)>();
        foreach (var r in table)
        {
            if (origin is not null && r.Origin != origin)
            {
                continue;
            }

            if (dest is not null && r.Dest != dest)
            {
                continue;
            }

            var when = by == "dep" ? r.SchedDep : r.SchedArr;
            if (when is null)
            {
                continue;
            }

            var gap = Math.Abs((Parse(when) - nearAt).TotalMinutes);
            if (gap <= windowMin)
            {
                hits.Add((gap, r));
            }
        }

        return hits
            .OrderBy(h => h.Gap)
            .ThenBy(h => h.Row.Rid, StringComparer.Ordinal)
            .Take(limit)
            .Select(h => h.Row)
            .ToList();
    }

    private static DateTime Parse(string s) =>
        DateTime.Parse(s.Replace('T', ' '), CultureInfo.InvariantCulture, DateTimeStyles.None);
}
