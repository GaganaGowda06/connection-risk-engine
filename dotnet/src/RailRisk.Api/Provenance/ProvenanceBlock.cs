using System.Text.Json;
using System.Text.Json.Nodes;
using RailRisk.Api.Ledger;

namespace RailRisk.Api.Provenance;

/// <summary>What the service can prove about a ledger: do its recorded runs match, and the MCT source.</summary>
public sealed record LedgerCheck(
    bool? RunsMatch,
    string RunsNote,
    JsonNode? Mct,
    string MctProblem,
    IReadOnlyList<string> RunProblems);

/// <summary>A port of check, sources and block in serving/provenance.py.</summary>
public static class ProvenanceBlock
{
    private static JsonObject RunsNow() => new()
    {
        ["arrival_model"] = Artifacts.ArrivalRun,
        ["arrival_calibration"] = Artifacts.CalibrationRun,
        ["pmiss_model"] = Artifacts.PmissRun,
        ["adaptive_gamma"] = Artifacts.AdaptiveGamma,
    };

    /// <summary>
    /// Compare the runs stamped in the ledger with the runs this service names. The MCT source is
    /// the ledger stamp. The Python service can also fall back to data/ref/mct.csv for a ledger
    /// with no stamp; this port does not read that file, so such a ledger reports no MCT source.
    /// </summary>
    public static LedgerCheck Check(LedgerStore store)
    {
        using var meta = store.ReadMeta("provenance");
        var root = meta?.RootElement;
        JsonElement? runs = root is { } r && r.TryGetProperty("runs", out var rr) ? rr : null;
        JsonNode? mct = root is { } r2 && r2.TryGetProperty("mct", out var mm) && mm.ValueKind == JsonValueKind.Object
            ? JsonNode.Parse(mm.GetRawText())
            : null;

        var problems = new List<string>();
        bool? runsMatch;
        string note;
        if (runs is null)
        {
            runsMatch = null;
            note = "the ledger does not record the runs that scored it";
        }
        else
        {
            var bad = RunsNow()
                .Where(kv => !SameValue(runs.Value, kv.Key, kv.Value!))
                .Select(kv => kv.Key)
                .ToList();
            runsMatch = bad.Count == 0;
            note = runsMatch.Value ? "" : "ledger scored by different runs: " + string.Join(", ", bad);
            if (bad.Count > 0)
            {
                problems.Add(note);
            }
        }

        string mctProblem;
        if (mct is null || mct is JsonObject o && o.ContainsKey("problem"))
        {
            mctProblem = (mct as JsonObject)?["problem"]?.GetValue<string>() is { Length: > 0 } p
                ? p
                : "no MCT source: not in the ledger and no data/ref/mct.csv";
        }
        else
        {
            mctProblem = "";
        }

        return new LedgerCheck(runsMatch, note, mctProblem.Length == 0 ? mct : null, mctProblem, problems);
    }

    private static bool SameValue(JsonElement runs, string key, JsonNode expected)
    {
        if (!runs.TryGetProperty(key, out var got))
        {
            return false;
        }

        return got.ValueKind switch
        {
            JsonValueKind.String => expected is JsonValue ev && ev.TryGetValue<string>(out var s) && s == got.GetString(),
            JsonValueKind.Number => expected is JsonValue nv && nv.TryGetValue<double>(out var d) && d == got.GetDouble(),
            _ => false,
        };
    }

    public static JsonObject Sources(string endpoint, LedgerCheck chk, string? clock, double guardFlagMin)
    {
        var s = new JsonObject
        {
            ["run_ids"] = Merge(new JsonObject { ["note"] = "the three frozen MLflow runs this service names" }, RunsNow()),
            ["arrival_model"] = new JsonObject { ["run_id"] = Artifacts.ArrivalRun, ["output"] = "point" },
            ["arrival_calibration"] = new JsonObject
            {
                ["run_id"] = Artifacts.CalibrationRun,
                ["method"] = "CQR plus adaptive conformal inference",
                ["gamma"] = Artifacts.AdaptiveGamma,
                ["outputs"] = "final_lo, final_hi, p_late_final",
            },
            ["pmiss_model"] = new JsonObject { ["run_id"] = Artifacts.PmissRun, ["output"] = "p_final" },
            ["adaptive_gamma"] = new JsonObject
            {
                ["value"] = Artifacts.AdaptiveGamma,
                ["set_in"] = "serving/artifacts.py, chosen on validation (DECISIONS.md)",
            },
            ["freshness_guard"] = new JsonObject { ["file"] = "reports/serving/guard_v2.json", ["flag_min"] = guardFlagMin },
            ["message_data"] = new JsonObject
            {
                ["as_of"] = clock,
                ["feed"] = "Darwin messages, UTC; times are the ledger clock and snap_time",
            },
            ["timetable"] = new JsonObject { ["feed"] = "Darwin schedule messages" },
            ["snapshot_grid_arrival"] = new JsonObject { ["horizons_min"] = new JsonArray(15, 60), ["set_in"] = "serving/engine.py" },
            ["snapshot_grid_pair"] = new JsonObject
            {
                ["horizons_min"] = new JsonArray(5, 15, 30, 60),
                ["config"] = "config/connections.yaml",
            },
            ["ledger"] = new JsonObject { ["note"] = "rows committed by the replay engine" },
            ["process"] = new JsonObject { ["note"] = "this service's clock" },
            ["request"] = new JsonObject { ["note"] = "echoed from the request" },
            ["ledger_runs"] = new JsonObject { ["matches_service"] = chk.RunsMatch, ["note"] = chk.RunsNote },
        };

        if (endpoint is "connection" or "health")
        {
            s["mct"] = chk.Mct?.DeepClone() ?? new JsonObject { ["missing"] = chk.MctProblem };
            s["timetable_and_mct"] = new JsonObject
            {
                ["timetable"] = "Darwin schedule messages",
                ["mct"] = "see sources.mct",
            };
        }

        return s;
    }

    public static JsonObject Block(string endpoint, LedgerCheck chk, string? clock, double guardFlagMin)
    {
        var fields = new JsonObject();
        foreach (var kv in ProvenanceMaps.FieldsFor(endpoint))
        {
            fields[kv.Key] = $"{kv.Value.Source}: {kv.Value.Column}";
        }

        return new JsonObject { ["fields"] = fields, ["sources"] = Sources(endpoint, chk, clock, guardFlagMin) };
    }

    private static JsonObject Merge(JsonObject a, JsonObject b)
    {
        foreach (var kv in b.ToList())
        {
            b.Remove(kv.Key);
            a[kv.Key] = kv.Value;
        }

        return a;
    }
}
