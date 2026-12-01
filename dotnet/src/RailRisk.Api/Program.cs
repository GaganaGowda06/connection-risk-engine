using RailRisk.Api;
using RailRisk.Api.Http;

var builder = WebApplication.CreateBuilder(args);

// The same variables the Python service reads: a directory that holds state.sqlite, and the guard
// file. They are read when the service is first needed, after every configuration source is loaded.
builder.Services.AddSingleton(sp =>
{
    var cfg = sp.GetRequiredService<IConfiguration>();
    return new ServiceContext(
        cfg["RAIL_SERVE_STATE"] ?? "data/sample/state_oot",
        GuardConfig.LoadFlagMin(cfg["RAIL_GUARD"]));
});

var app = builder.Build();
Handlers.Map(app);
app.Run();

public partial class Program;
