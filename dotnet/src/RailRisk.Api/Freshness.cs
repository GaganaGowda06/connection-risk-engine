using System.Globalization;
using System.Text.Json;
using RailRisk.Api.Ledger;

namespace RailRisk.Api;

/// <summary>The freshness threshold from the guard file, as the Python service reads it.</summary>
public static class GuardConfig
{
    /// <summary>The Python Guard default, used when the guard file is absent.</summary>
    public const double DefaultFlagMin = 12.0;

    public static double LoadFlagMin(string? path = null)
    {
        path ??= Environment.GetEnvironmentVariable("RAIL_GUARD") ?? "reports/serving/guard_v2.json";
        if (!File.Exists(path))
        {
            return DefaultFlagMin;
        }

        using var doc = JsonDocument.Parse(File.ReadAllText(path));
        return doc.RootElement.TryGetProperty("flag_min", out var f) ? f.GetDouble() : DefaultFlagMin;
    }
}

/// <summary>
/// The freshness block of every response: the ledger clock, the age of the last message at that
/// clock and the stale flag. A port of _meta in serving/app.py. HoursDone is null here and is
/// filled by /health, as in the Python service.
/// </summary>
public sealed record Freshness(
    string? DataAsOf,
    double? FeedAgeMin,
    bool Stale,
    string StaleReason,
    long? HoursDone)
{
    public static Freshness Compute(LedgerStore store, double flagMin)
    {
        var fresh = store.LoadFresh();
        if (fresh is null)
        {
            return new Freshness(null, null, true, "no data ingested yet", 0);
        }

        var clock = DateTimeOffset.Parse(fresh.Clock, CultureInfo.InvariantCulture);
        var clockMin = (long)Math.Floor(clock.ToUnixTimeSeconds() / 60.0);
        var age = fresh.LastMinute is long last ? (double)(clockMin - last) : 1e6;
        var stale = age > flagMin;
        return new Freshness(
            FormatClock(clock),
            Math.Round(age, 1),
            stale,
            stale ? $"no message for {age.ToString("F0", CultureInfo.InvariantCulture)} min" : "",
            null);
    }

    /// <summary>The clock as pandas prints a Timestamp, for example 2026-10-17 19:00:00+00:00.</summary>
    public static string FormatClock(DateTimeOffset t) => t.ToString("yyyy-MM-dd HH:mm:sszzz", CultureInfo.InvariantCulture);
}
