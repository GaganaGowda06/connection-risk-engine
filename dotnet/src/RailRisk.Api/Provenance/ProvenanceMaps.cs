namespace RailRisk.Api.Provenance;

/// <summary>
/// Where every number the service returns comes from (GOAL test 8). A port of the field maps in
/// serving/provenance.py. Each entry is a response field, its source key and the ledger column or
/// note behind it. The Python maps are exported to a fixture and the two are compared in the tests.
/// </summary>
public static class ProvenanceMaps
{
    public const string MctRule =
        "TSI time for the arriving and departing operator pair, else the station MSN time; no value is assumed";

    public readonly record struct Entry(string Source, string Column);

    private static Entry E(string s, string c) => new(s, c);

    private static readonly (string Key, Entry Value)[] Health =
    [
        ("data_as_of", E("message_data", "clock of the last committed replay hour")),
        ("feed_age_min", E("message_data", "minutes from the last message to data_as_of")),
        ("hours_done", E("ledger", "count of committed replay hours")),
        ("stale", E("freshness_guard", "feed silence above flag_min")),
        ("stale_reason", E("freshness_guard", "text of the silence")),
        ("uptime_s", E("process", "seconds since the service started")),
        ("status", E("freshness_guard", "degraded when stale")),
        ("ids.arrival_model", E("run_ids", "serving/artifacts.py")),
        ("ids.arrival_calibration", E("run_ids", "serving/artifacts.py")),
        ("ids.pmiss_model", E("run_ids", "serving/artifacts.py")),
        ("ids.adaptive_gamma", E("adaptive_gamma", "serving/artifacts.py")),
    ];

    private static readonly (string Key, Entry Value)[] RiskSnap =
    [
        ("horizon_min", E("snapshot_grid_arrival", "minutes before planned arrival the snapshot was taken")),
        ("scored_at", E("message_data", "snap_time: only messages stamped before it were used")),
        ("route", E("timetable", "route of the service")),
        ("point_min", E("arrival_model", "point")),
        ("range80_min", E("arrival_calibration", "final_lo, final_hi")),
        ("p_delay_15", E("arrival_calibration", "p_late_final")),
        ("fallback_weight", E("freshness_guard", "fallback_w")),
        ("stale", E("freshness_guard", "stale")),
        ("stale_reason", E("freshness_guard", "stale_reason")),
        ("sched_arr", E("timetable", "arrival.pt_arr: scheduled arrival at the route destination")),
    ];

    private static readonly (string Key, Entry Value)[] ConnSnap =
    [
        ("horizon_min", E("snapshot_grid_pair", "minutes before the outbound scheduled departure")),
        ("scored_at", E("message_data", "snap_time: only messages stamped before it were used")),
        ("hub", E("timetable", "hub of the interchange")),
        ("p_miss", E("pmiss_model", "p_final")),
        ("fallback_weight", E("freshness_guard", "fallback_w")),
        ("slack_min", E("timetable_and_mct", "planned gap minus mct_min")),
        ("mct_min", E("mct", "minutes from the MCT table for this station and operator pair")),
        ("inbound_arrived", E("message_data", "inbound arrival message seen before scored_at")),
        ("sched_arr_in", E("timetable", "pair.plan_arr_in: scheduled arrival of the inbound at the hub")),
        ("sched_dep_out", E("timetable", "pair.plan_dep_out: scheduled departure of the outbound from the hub")),
        ("in_toc", E("timetable", "pair.in_toc: operator code of the inbound")),
        ("out_toc", E("timetable", "pair.out_toc: operator code of the outbound")),
        ("stale", E("freshness_guard", "stale")),
        ("stale_reason", E("freshness_guard", "stale_reason")),
    ];

    private static readonly (string Key, Entry Value)[] InboundRow =
    [
        ("rid", E("request", "echo")),
        ("planned_arrival", E("timetable", "plan_arr_in")),
        ("connections_scored", E("ledger", "count of pair rows for this inbound")),
        ("latest_p_miss", E("pmiss_model", "p_final of the latest snapshot")),
        ("stale", E("freshness_guard", "stale")),
    ];

    private static readonly Entry ServiceToc = E("timetable", "pair.out_toc or pair.in_toc; null when the service is in no scored connection");

    private static readonly (string Key, Entry Value)[] ServiceRow =
    [
        ("rid", E("ledger", "arrival.rid or pair.in_rid or pair.out_rid")),
        ("toc", ServiceToc),
        ("origin", E("timetable", "first part of arrival.route, or pair.hub for a departure from a hub")),
        ("dest", E("timetable", "second part of arrival.route, or pair.hub for an arrival at a hub")),
        ("sched_dep", E("timetable", "pair.plan_dep_out at the origin; null when no scored connection departs from it")),
        ("sched_arr", E("timetable", "arrival.pt_arr at the destination, or pair.plan_arr_in at a hub")),
        ("has_risk", E("ledger", "the service has rows in the arrival table, so /risk answers")),
    ];

    private static readonly string[] ServiceQueryKeys = ["origin", "dest", "near", "by", "window_min", "limit"];

    private static readonly string[] FreshKeys = ["data_as_of", "feed_age_min", "stale", "stale_reason"];

    private static void Expand(Dictionary<string, Entry> into, string prefix, IEnumerable<(string Key, Entry Value)> spec)
    {
        foreach (var (k, v) in spec)
        {
            into[$"{prefix}.{k}"] = v;
        }
    }

    private static Entry Of(string key) => Health.First(h => h.Key == key).Value;

    /// <summary>The field map of one endpoint, in the order the Python service builds it.</summary>
    public static IReadOnlyList<KeyValuePair<string, Entry>> FieldsFor(string endpoint)
    {
        var map = new Dictionary<string, Entry>();
        var order = new List<string>();

        void Put(string k, Entry v)
        {
            if (!map.ContainsKey(k))
            {
                order.Add(k);
            }

            map[k] = v;
        }

        void PutAll(string prefix, IEnumerable<(string Key, Entry Value)> spec)
        {
            foreach (var (k, v) in spec)
            {
                Put($"{prefix}.{k}", v);
            }
        }

        void PutBase()
        {
            foreach (var k in FreshKeys)
            {
                Put($"freshness.{k}", Of(k));
            }

            Put("freshness.hours_done", Of("hours_done"));
            foreach (var h in Health.Where(h => h.Key.StartsWith("ids.", StringComparison.Ordinal)))
            {
                Put(h.Key, h.Value);
            }
        }

        switch (endpoint)
        {
            case "health":
                foreach (var (k, v) in Health)
                {
                    Put(k, v);
                }

                break;
            case "risk":
                Put("rid", E("request", "echo"));
                Put("toc", ServiceToc);
                PutBase();
                PutAll("snapshots[]", RiskSnap);
                PutAll("latest", RiskSnap);
                break;
            case "connection":
                Put("in_rid", E("request", "echo"));
                Put("out_rid", E("request", "echo"));
                PutBase();
                PutAll("snapshots[]", ConnSnap);
                PutAll("latest", ConnSnap);
                break;
            case "services":
                PutBase();
                foreach (var k in ServiceQueryKeys)
                {
                    Put($"query.{k}", E("request", "echo of the request"));
                }

                PutAll("services[]", ServiceRow);
                break;
            case "inbound":
                Put("hub", E("request", "echo"));
                PutBase();
                PutAll("arrivals[]", InboundRow);
                break;
            default:
                throw new KeyNotFoundException(endpoint);
        }

        return order.Select(k => new KeyValuePair<string, Entry>(k, map[k])).ToList();
    }
}
