namespace RailRisk.Api;

/// <summary>
/// The frozen run ids this service names. They are the same constants as
/// src/rail_risk/serving/artifacts.py. A ledger scored by other runs is refused.
/// </summary>
public static class Artifacts
{
    public const string ArrivalRun = "1e197857e96a41e8ad5d350d204307ed";
    public const string CalibrationRun = "c0a08ab4dfd8453380d3459a537ab27d";
    public const string PmissRun = "cd4ac6e9d4fd4d999bb7216d450f600d";
    public const double AdaptiveGamma = 0.05;
}
