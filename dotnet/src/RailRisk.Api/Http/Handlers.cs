using System.Diagnostics;
using System.Globalization;
using System.Text.Json.Nodes;
using Microsoft.Data.Sqlite;
using RailRisk.Api.Ledger;
using RailRisk.Api.Provenance;

namespace RailRisk.Api.Http;

/// <summary>
/// The five endpoints. Each is a port of the matching function in src/rail_risk/serving/app.py: the
/// same checks in the same order, the same fields, the same status codes. A request is a lookup in
/// the ledger and nothing is scored here.
/// </summary>
public static class Handlers
{
    private static readonly string[] Hubs = ["BHM", "MAN", "BRI"];

    public static void Map(WebApplication app)
    {
        var log = app.Logger;
        app.MapGet("/health", (ServiceContext s) => Run(() => Health(s)));
        app.MapPost("/risk", (HttpContext c, ServiceContext s) => RunAsync(() => Risk(c, s, log)));
        app.MapPost("/connection", (HttpContext c, ServiceContext s) => RunAsync(() => Connection(c, s, log)));
        app.MapGet("/inbound", (HttpContext c, ServiceContext s) => Run(() => Inbound(c, s)));
        app.MapGet("/services", (HttpContext c, ServiceContext s) => Run(() => Services(c, s)));
    }

    // ---- error mapping: ApiError keeps its status, an unreadable ledger is a 503 ---------------

    private static IResult Run(Func<IResult> body)
    {
        try
        {
            return body();
        }
        catch (Exception e)
        {
            return Fail(e);
        }
    }

    private static async Task<IResult> RunAsync(Func<Task<IResult>> body)
    {
        try
        {
            return await body();
        }
        catch (Exception e)
        {
            return Fail(e);
        }
    }

    private static IResult Fail(Exception e) => e switch
    {
        ApiError a => Detail(a.Status, a.Detail),
        FileNotFoundException f => Detail(503, $"state not ready: {f.Message}"),
        SqliteException q => Detail(503, $"state not ready: {q.Message}"),
        _ => throw e,
    };

    private static IResult Detail(int status, object detail)
    {
        var body = new JsonObject { ["detail"] = detail is JsonNode n ? n : JsonValue.Create(detail.ToString()) };
        return Results.Text(body.ToJsonString(), "application/json", statusCode: status);
    }

    private static IResult Ok(JsonNode body) => Results.Text(body.ToJsonString(), "application/json");

    // ---- shared pieces --------------------------------------------------------------------------

    /// <summary>Python _clean: a number that is not finite becomes null.</summary>
    private static JsonNode? Num(double? v) => v is double d && double.IsFinite(d) ? JsonValue.Create(d) : null;

    private static JsonNode? Str(string? v) => v is null ? null : JsonValue.Create(v);

    private static JsonObject Ids() => new()
    {
        ["arrival_model"] = Artifacts.ArrivalRun,
        ["arrival_calibration"] = Artifacts.CalibrationRun,
        ["pmiss_model"] = Artifacts.PmissRun,
        ["adaptive_gamma"] = Artifacts.AdaptiveGamma,
    };

    private static JsonObject FreshnessJson(Freshness f) => new()
    {
        ["data_as_of"] = f.DataAsOf,
        ["feed_age_min"] = f.FeedAgeMin,
        ["stale"] = f.Stale,
        ["stale_reason"] = f.StaleReason,
        ["hours_done"] = f.HoursDone,
    };

    /// <summary>Refuse (503) when the ledger's runs differ from the ones this service names, or, for
    /// a connection answer, when the MCT source is unknown.</summary>
    private static LedgerCheck Check(LedgerStore store, bool needMct = false)
    {
        var chk = ProvenanceBlock.Check(store);
        if (chk.RunProblems.Count > 0)
        {
            throw new ApiError(503, string.Join("; ", chk.RunProblems));
        }

        if (needMct && chk.MctProblem.Length > 0)
        {
            throw new ApiError(503, $"mct_min has no source: {chk.MctProblem}");
        }

        return chk;
    }

    private static JsonObject Prov(string endpoint, LedgerCheck chk, Freshness f, ServiceContext s) =>
        ProvenanceBlock.Block(endpoint, chk, f.DataAsOf, s.FlagMin);

    private static double Ms(Stopwatch w) => Math.Round(w.Elapsed.TotalMilliseconds, 2);

    // ---- /health --------------------------------------------------------------------------------

    private static IResult Health(ServiceContext s)
    {
        using var store = s.Open();
        var f = Freshness.Compute(store, s.FlagMin) with { HoursDone = store.HoursCount() };
        var chk = ProvenanceBlock.Check(store);
        var problems = new JsonArray();
        foreach (var p in chk.RunProblems)
        {
            problems.Add(p);
        }

        if (chk.MctProblem.Length > 0)
        {
            problems.Add(chk.MctProblem);
        }

        var body = FreshnessJson(f);
        body["ids"] = Ids();
        body["uptime_s"] = Math.Round((DateTimeOffset.UtcNow - s.Started).TotalSeconds, 1);
        body["status"] = f.Stale || problems.Count > 0 ? "degraded" : "ok";
        body["problems"] = problems;
        var prov = Prov("health", chk, f, s);
        prov["checks"] = new JsonObject
        {
            ["ledger_runs_match_service"] = chk.RunsMatch,
            ["ledger_runs_note"] = chk.RunsNote,
        };
        body["provenance"] = prov;
        return Ok(body);
    }

    // ---- /risk ----------------------------------------------------------------------------------

    private static async Task<IResult> Risk(HttpContext ctx, ServiceContext s, ILogger log)
    {
        var w = Stopwatch.StartNew();
        var body = await Validation.RidBody(ctx.Request, "rid");
        var rid = body["rid"];
        using var store = s.Open();
        var chk = Check(store);
        var rows = store.Risk(rid);
        var f = Freshness.Compute(store, s.FlagMin);
        string? toc = rows.Count > 0 ? ServiceTable.Toc(s.ServiceTableFor(store, f.DataAsOf ?? "None"), rid) : null;
        if (rows.Count == 0)
        {
            throw new ApiError(404, "no snapshot for this service yet");
        }

        var snaps = rows.Select(r => new JsonObject
        {
            ["horizon_min"] = r.HorizonMin,
            ["scored_at"] = r.SnapTime,
            ["route"] = r.Route,
            ["point_min"] = Num(r.Point),
            ["range80_min"] = new JsonArray(Num(r.FinalLo), Num(r.FinalHi)),
            ["p_delay_15"] = Num(r.PLateFinal),
            ["stale"] = r.Stale,
            ["fallback_weight"] = Num(r.FallbackW),
            ["stale_reason"] = r.StaleReason ?? "",
            ["sched_arr"] = Str(r.PtArr),
        }).ToList();

        var latest = (JsonObject)snaps[^1].DeepClone();
        var snapArray = new JsonArray();
        foreach (var x in snaps)
        {
            snapArray.Add(x);
        }

        var result = new JsonObject
        {
            ["rid"] = rid,
            ["toc"] = Str(toc),
            ["snapshots"] = snapArray,
            ["latest"] = latest,
            ["freshness"] = FreshnessJson(f),
            ["ids"] = Ids(),
            ["provenance"] = Prov("risk", chk, f, s),
        };
        log.LogInformation("risk rid={Rid} ms={Ms} stale={Stale}", rid, Ms(w), f.Stale);
        return Ok(result);
    }

    // ---- /connection ----------------------------------------------------------------------------

    private static async Task<IResult> Connection(HttpContext ctx, ServiceContext s, ILogger log)
    {
        var w = Stopwatch.StartNew();
        var body = await Validation.RidBody(ctx.Request, "in_rid", "out_rid");
        using var store = s.Open();
        var chk = Check(store, needMct: true);
        var rows = store.Pair(body["in_rid"], body["out_rid"]);
        var f = Freshness.Compute(store, s.FlagMin);
        if (rows.Count == 0)
        {
            throw new ApiError(404, "no scored connection for this pair yet");
        }

        var snaps = rows.Select(r => new JsonObject
        {
            ["horizon_min"] = r.HorizonMin,
            ["scored_at"] = r.SnapTime,
            ["hub"] = r.Hub,
            ["p_miss"] = Num(r.PFinal),
            ["fallback_weight"] = Num(r.FallbackW),
            ["slack_min"] = Num(r.SlackMin),
            ["mct_min"] = Num(r.MctMin),
            ["inbound_arrived"] = r.InboundArrived,
            ["stale"] = r.Stale,
            ["stale_reason"] = r.StaleReason ?? "",
            ["sched_arr_in"] = Str(r.PlanArrIn),
            ["sched_dep_out"] = Str(r.PlanDepOut),
            ["in_toc"] = Str(r.InToc),
            ["out_toc"] = Str(r.OutToc),
        }).ToList();

        var latest = (JsonObject)snaps[^1].DeepClone();
        var snapArray = new JsonArray();
        foreach (var x in snaps)
        {
            snapArray.Add(x);
        }

        var result = new JsonObject
        {
            ["in_rid"] = body["in_rid"],
            ["out_rid"] = body["out_rid"],
            ["snapshots"] = snapArray,
            ["latest"] = latest,
            ["freshness"] = FreshnessJson(f),
            ["ids"] = Ids(),
            ["provenance"] = Prov("connection", chk, f, s),
        };
        log.LogInformation("connection ms={Ms} stale={Stale}", Ms(w), f.Stale);
        return Ok(result);
    }

    // ---- /inbound -------------------------------------------------------------------------------

    private static IResult Inbound(HttpContext ctx, ServiceContext s)
    {
        var q = new Validation.Query(ctx.Request.Query);
        var hub = q.Hub("hub");
        var limit = q.Int("limit", 50, 1, 500);
        var at = q.Text("at", new System.Text.RegularExpressions.Regex(@"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}\z"));
        q.ThrowIfInvalid();

        using var store = s.Open();
        var chk = Check(store);
        var f = Freshness.Compute(store, s.FlagMin);
        if (f.DataAsOf is null)
        {
            throw new ApiError(503, "no data yet");
        }

        var clock = at is not null
            ? DateTime.Parse(at.Replace('T', ' '), CultureInfo.InvariantCulture)
            : DateTimeOffset.Parse(f.DataAsOf, CultureInfo.InvariantCulture).UtcDateTime;
        const string fmt = "yyyy-MM-dd HH:mm:ss";
        var rows = store.InboundSummary(
            hub!,
            clock.AddMinutes(-15).ToString(fmt, CultureInfo.InvariantCulture),
            clock.AddMinutes(60).ToString(fmt, CultureInfo.InvariantCulture),
            limit);

        var arrivals = new JsonArray();
        foreach (var r in rows)
        {
            arrivals.Add(new JsonObject
            {
                ["rid"] = r.InRid,
                ["planned_arrival"] = Str(r.PlanArrIn),
                ["connections_scored"] = r.N,
                ["latest_p_miss"] = Num(r.PFinal),
                ["stale"] = r.Stale ?? true,
            });
        }

        return Ok(new JsonObject
        {
            ["hub"] = hub,
            ["arrivals"] = arrivals,
            ["freshness"] = FreshnessJson(f),
            ["ids"] = Ids(),
            ["provenance"] = Prov("inbound", chk, f, s),
        });
    }

    // ---- /services ------------------------------------------------------------------------------

    private static IResult Services(HttpContext ctx, ServiceContext s)
    {
        var q = new Validation.Query(ctx.Request.Query);
        var origin = q.Station("origin");
        var dest = q.Station("dest");
        var near = q.Minute("near", required: true);
        var window = q.Int("window_min", 20, 1, 180);
        var limit = q.Int("limit", 10, 1, 50);
        var by = q.OneOf("by", ["dep", "arr"], "dep");
        q.ThrowIfInvalid();
        if (origin is null && dest is null)
        {
            throw new ApiError(422, "give origin, dest or both (three-letter station codes)");
        }

        using var store = s.Open();
        var chk = Check(store);
        var f = Freshness.Compute(store, s.FlagMin);
        var o = origin?.ToUpperInvariant();
        var d = dest?.ToUpperInvariant();
        var nearT = near!.Replace(' ', 'T');
        var table = s.ServiceTableFor(store, f.DataAsOf ?? "None");
        var rows = ServiceTable.Find(table, o, d, nearT, window, by!, limit);

        var list = new JsonArray();
        foreach (var r in rows)
        {
            list.Add(new JsonObject
            {
                ["rid"] = r.Rid,
                ["toc"] = Str(r.Toc),
                ["origin"] = Str(r.Origin),
                ["dest"] = Str(r.Dest),
                ["sched_dep"] = Str(r.SchedDep),
                ["sched_arr"] = Str(r.SchedArr),
                ["has_risk"] = r.HasRisk,
            });
        }

        return Ok(new JsonObject
        {
            ["query"] = new JsonObject
            {
                ["origin"] = Str(o),
                ["dest"] = Str(d),
                ["near"] = nearT,
                ["by"] = by,
                ["window_min"] = window,
                ["limit"] = limit,
            },
            ["services"] = list,
            ["freshness"] = FreshnessJson(f),
            ["ids"] = Ids(),
            ["provenance"] = Prov("services", chk, f, s),
        });
    }
}
