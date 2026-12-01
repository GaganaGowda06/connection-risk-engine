using System.Net.Http.Json;
using System.Text.Json;
using Microsoft.AspNetCore.Mvc.Testing;
using Microsoft.Data.Sqlite;

namespace RailRisk.Tests;

/// <summary>
/// The service running in memory against a copy of the committed sample ledger, optionally damaged
/// first. Each instance has its own copy, so tests never touch the committed file.
/// </summary>
internal sealed class Api : IDisposable
{
    private readonly WebApplicationFactory<Program> _factory;
    private readonly string? _dir;

    private Api(WebApplicationFactory<Program> factory, string? dir)
    {
        _factory = factory;
        _dir = dir;
        Client = factory.CreateClient();
    }

    public HttpClient Client { get; }

    public static Api Sample(Action<SqliteConnection>? damage = null)
    {
        var dir = Path.Combine(Path.GetTempPath(), "railrisk-api-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(dir);
        var path = Path.Combine(dir, "state.sqlite");
        File.Copy(SamplePaths.Ledger, path);
        if (damage is not null)
        {
            using var con = new SqliteConnection($"Data Source={path}");
            con.Open();
            damage(con);
        }

        return At(dir, dir);
    }

    public static Api At(string stateDir, string? cleanup = null) =>
        new(new WebApplicationFactory<Program>().WithWebHostBuilder(b => b.UseSetting("RAIL_SERVE_STATE", stateDir)), cleanup);

    public async Task<(int Status, JsonElement Body)> Get(string path) => await Read(await Client.GetAsync(path));

    public async Task<(int Status, JsonElement Body)> Post(string path, object body) =>
        await Read(await Client.PostAsJsonAsync(path, body));

    public async Task<(int Status, JsonElement Body)> PostRaw(string path, string json) =>
        await Read(await Client.PostAsync(path, new StringContent(json, System.Text.Encoding.UTF8, "application/json")));

    public async Task<(int Status, JsonElement Body)> Send(string method, string url, string? json) =>
        await Read(await Client.SendAsync(new HttpRequestMessage(new HttpMethod(method), url)
        {
            Content = json is null ? null : new StringContent(json, System.Text.Encoding.UTF8, "application/json"),
        }));

    private static async Task<(int, JsonElement)> Read(HttpResponseMessage r)
    {
        using var doc = JsonDocument.Parse(await r.Content.ReadAsStringAsync());
        return ((int)r.StatusCode, doc.RootElement.Clone());
    }

    public static void Exec(SqliteConnection con, string sql)
    {
        using var cmd = con.CreateCommand();
        cmd.CommandText = sql;
        cmd.ExecuteNonQuery();
    }

    public static string Scalar(SqliteConnection con, string sql)
    {
        using var cmd = con.CreateCommand();
        cmd.CommandText = sql;
        return (string)cmd.ExecuteScalar()!;
    }

    public void Dispose()
    {
        Client.Dispose();
        _factory.Dispose();
        SqliteConnection.ClearAllPools();
        if (_dir is not null && Directory.Exists(_dir))
        {
            Directory.Delete(_dir, true);
        }
    }
}
