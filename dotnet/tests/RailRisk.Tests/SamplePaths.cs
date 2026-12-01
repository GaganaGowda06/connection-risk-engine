namespace RailRisk.Tests;

internal static class SamplePaths
{
    /// <summary>The committed sample ledger, found by walking up to the repository root.</summary>
    public static string Ledger
    {
        get
        {
            var dir = new DirectoryInfo(AppContext.BaseDirectory);
            while (dir is not null)
            {
                var candidate = Path.Combine(dir.FullName, "data", "sample", "state_oot", "state.sqlite");
                if (File.Exists(candidate))
                {
                    return candidate;
                }
                dir = dir.Parent;
            }
            throw new FileNotFoundException("data/sample/state_oot/state.sqlite not found above the test directory");
        }
    }
}
