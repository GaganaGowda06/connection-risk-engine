using System.Text.Json;
using Microsoft.AspNetCore.Mvc.Testing;

namespace RailRisk.Tests;

public class HealthEndpointTests : IClassFixture<WebApplicationFactory<Program>>
{
    private readonly WebApplicationFactory<Program> _factory;

    public HealthEndpointTests(WebApplicationFactory<Program> factory)
    {
        var dir = Path.GetDirectoryName(SamplePaths.Ledger)!;
        Environment.SetEnvironmentVariable("RAIL_SERVE_STATE", dir);
        _factory = factory;
    }

    [Fact]
    public async Task HealthReportsTheLedgerClockAndHours()
    {
        var client = _factory.CreateClient();
        var res = await client.GetAsync("/health");
        res.EnsureSuccessStatusCode();
        using var doc = JsonDocument.Parse(await res.Content.ReadAsStringAsync());
        Assert.Equal("2026-10-17 19:00:00+00:00", doc.RootElement.GetProperty("data_as_of").GetString());
        Assert.Equal(1, doc.RootElement.GetProperty("hours_done").GetInt64());
    }
}
