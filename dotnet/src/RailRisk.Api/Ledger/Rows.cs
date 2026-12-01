namespace RailRisk.Api.Ledger;

/// <summary>One row of the arrival table, only the columns the endpoints read.</summary>
public sealed record ArrivalRow(
    string Rid,
    string Route,
    long HorizonMin,
    string SnapTime,
    string? PtArr,
    double? Point,
    double? FinalLo,
    double? FinalHi,
    double? PLateFinal,
    bool Stale,
    string? StaleReason,
    double FallbackW);

/// <summary>One row of the pair table, only the columns the endpoints read.</summary>
public sealed record PairRow(
    string Hub,
    string InRid,
    string OutRid,
    string? InToc,
    string? OutToc,
    long HorizonMin,
    string SnapTime,
    string? PlanArrIn,
    string? PlanDepOut,
    double? SlackMin,
    double? MctMin,
    long? Nya,
    double? PFinal,
    bool Stale,
    string? StaleReason,
    double FallbackW)
{
    /// <summary>
    /// True when the inbound had arrived by the snapshot. The Python service reads a missing flag as
    /// NaN, which is truthy, so "not nya" is false: only an explicit 0 means arrived.
    /// </summary>
    public bool InboundArrived => Nya == 0;
}

/// <summary>One inbound service in the window, with its latest scored probability.</summary>
public sealed record InboundSummaryRow(
    string InRid,
    string? PlanArrIn,
    long N,
    double? PFinal,
    bool? Stale);

/// <summary>One row of the derived service table behind /services and the toc on /risk.</summary>
public sealed record ServiceRow(
    string Rid,
    string? Toc,
    string? Origin,
    string? Dest,
    string? SchedDep,
    string? SchedArr,
    bool HasRisk);

/// <summary>The ledger clock and the minute of the last message at that clock.</summary>
public sealed record FreshRecord(string Clock, long? LastMinute);
