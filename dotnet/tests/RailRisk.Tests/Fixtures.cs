using System.Text.Json;

namespace RailRisk.Tests;

/// <summary>The Python service output on the sample ledger, written by dotnet/parity/export_stage2_fixtures.py.</summary>
internal static class Fixtures
{
    private static readonly Lazy<JsonDocument> Doc = new(() =>
        JsonDocument.Parse(File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "fixtures", "stage2_python.json"))));

    public static JsonElement Root => Doc.Value.RootElement;

    public static string Clock => Root.GetProperty("clock").GetString()!;

    public static double FlagMin => Root.GetProperty("flag_min").GetDouble();

    public static JsonElement ToElement(object value) => JsonSerializer.SerializeToElement(value);
}
