using Microsoft.Data.Sqlite;

namespace RailRisk.Tests;

/// <summary>Keys taken from the sample ledger, the same ones the Python tests use.</summary>
internal static class SampleFacts
{
    public const string Rid = "202610176700683";
    public const string Out = "202610176742156";

    public static string FirstRiskRid() => Scalar("select rid from arrival limit 1");

    public static string FirstBhmArrival() => Scalar("select min(plan_arr_in) from pair where hub='BHM'")[..16];

    private static string Scalar(string sql)
    {
        using var con = new SqliteConnection($"Data Source={SamplePaths.Ledger};Mode=ReadOnly");
        con.Open();
        using var cmd = con.CreateCommand();
        cmd.CommandText = sql;
        return (string)cmd.ExecuteScalar()!;
    }
}
