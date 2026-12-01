using RailRisk.Api.Ledger;

var builder = WebApplication.CreateBuilder(args);
var app = builder.Build();

// Same variable the Python service uses: a directory that holds state.sqlite.
var stateDir = Environment.GetEnvironmentVariable("RAIL_SERVE_STATE") ?? "data/sample/state_oot";
var ledgerPath = Path.Combine(stateDir, "state.sqlite");

// Stage 1 only: a ledger-backed health stub. The full /health contract (provenance, freshness
// guard, problems list) is built in Stage 3 and checked against the Python service in Stage 4.
app.MapGet("/health", () =>
{
    using var store = new LedgerStore(ledgerPath);
    using var fresh = store.ReadMeta("fresh");
    var clock = fresh?.RootElement.GetProperty("clock").GetString();
    return Results.Ok(new { data_as_of = clock, hours_done = store.HoursCount() });
});

app.Run();

public partial class Program;
