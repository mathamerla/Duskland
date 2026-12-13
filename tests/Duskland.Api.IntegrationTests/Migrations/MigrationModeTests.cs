using System.Diagnostics;
using System.Net;
using System.Net.Sockets;
using Npgsql;
using Testcontainers.PostgreSql;

namespace Duskland.Api.IntegrationTests.Migrations;

public class MigrationModeTests
{
    [Fact]
    public async Task MigrationMode_AppliesBothModulesWithoutHttp_AndPreservesDataOnRepeat()
    {
        await using var database = new PostgreSqlBuilder("postgres:16-alpine").Build();
        await database.StartAsync();
        // Binding HTTP would fail: migration mode must complete despite this occupied port.
        using var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        var port = ((IPEndPoint)listener.LocalEndpoint).Port;
        Assert.Equal(0, await Migrate(database.GetConnectionString(), port));
        Assert.Equal(3L, await Scalar(database, "SELECT count(*) FROM product.\"__EFMigrationsHistory\""));
        Assert.Equal(2L, await Scalar(database, "SELECT count(*) FROM inventory.\"__EFMigrationsHistory\""));
        await Execute(database, """
            INSERT INTO product."Products" ("Id", "StoreId", "SKU", "Name", "Price", "IsActive", "CreatedAt", "Version")
            VALUES (gen_random_uuid(), gen_random_uuid(), 'repeat-test', 'Preserved', 10, true, now(), gen_random_uuid())
            """);
        Assert.Equal(0, await Migrate(database.GetConnectionString(), port));
        Assert.Equal(1L, await Scalar(database, "SELECT count(*) FROM product.\"Products\""));
    }

    [Fact]
    public async Task MigrationMode_InventoryFailureKeepsProducts_AndCanResume()
    {
        await using var database = new PostgreSqlBuilder("postgres:16-alpine").Build();
        await database.StartAsync();
        // Deliberate conflict in a disposable database, never in a user's schema.
        await Execute(database, "CREATE SCHEMA inventory; CREATE TABLE inventory.\"Stocks\" (broken int)");
        Assert.NotEqual(0, await Migrate(database.GetConnectionString(), 0));
        Assert.Equal(3L, await Scalar(database, "SELECT count(*) FROM product.\"__EFMigrationsHistory\""));
        await Execute(database, "DROP TABLE inventory.\"Stocks\"");
        Assert.Equal(0, await Migrate(database.GetConnectionString(), 0));
        Assert.Equal(2L, await Scalar(database, "SELECT count(*) FROM inventory.\"__EFMigrationsHistory\""));
    }

    [Fact]
    public async Task NormalMode_DoesNotMigrate_AndHealthTracksDatabaseAvailability()
    {
        await using var database = new PostgreSqlBuilder("postgres:16-alpine").Build();
        await database.StartAsync();
        using var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        var port = ((IPEndPoint)listener.LocalEndpoint).Port;
        listener.Stop();
        using var process = Start(database.GetConnectionString(), port, migrate: false);
        var output = process.StandardOutput.ReadToEndAsync();
        var error = process.StandardError.ReadToEndAsync();
        try
        {
            using var client = new HttpClient { BaseAddress = new Uri($"http://127.0.0.1:{port}"), Timeout = TimeSpan.FromSeconds(5) };
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(30));
            while (true)
            {
                try
                {
                    var response = await client.GetAsync("/health", timeout.Token);
                    Assert.Equal(HttpStatusCode.OK, response.StatusCode);
                    break;
                }
                catch (HttpRequestException) when (!process.HasExited)
                {
                    await Task.Delay(100, timeout.Token);
                }
            }
            Assert.Equal(0L, await Scalar(database,
                "SELECT count(*) FROM information_schema.tables WHERE table_schema IN ('product', 'inventory')"));
            await database.StopAsync();
            Assert.Equal(HttpStatusCode.ServiceUnavailable, (await client.GetAsync("/health")).StatusCode);
        }
        finally
        {
            if (!process.HasExited) process.Kill(entireProcessTree: true);
            await process.WaitForExitAsync();
            await Task.WhenAll(output, error);
        }
    }

    private static Process Start(string connectionString, int port, bool migrate)
    {
        var start = new ProcessStartInfo("dotnet")
        {
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false
        };
        start.ArgumentList.Add(typeof(Program).Assembly.Location);
        if (migrate) start.ArgumentList.Add("--migrate");
        start.Environment["ConnectionStrings__ProductConnection"] = connectionString;
        start.Environment["ASPNETCORE_URLS"] = $"http://127.0.0.1:{port}";
        start.Environment["ASPNETCORE_ENVIRONMENT"] = "Production";
        return Process.Start(start)!;
    }

    private static async Task<int> Migrate(string connectionString, int port)
    {
        using var process = Start(connectionString, port, migrate: true);
        var output = process.StandardOutput.ReadToEndAsync();
        var error = process.StandardError.ReadToEndAsync();
        try
        {
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(45));
            await process.WaitForExitAsync(timeout.Token);
            var logs = await output + await error;
            Assert.DoesNotContain("Now listening on", logs);
            Assert.DoesNotContain(connectionString, logs);
            return process.ExitCode;
        }
        finally
        {
            if (!process.HasExited)
            {
                process.Kill(entireProcessTree: true);
                await process.WaitForExitAsync();
            }
        }
    }

    private static async Task<object?> Scalar(PostgreSqlContainer database, string sql)
    {
        await using var connection = new NpgsqlConnection(database.GetConnectionString());
        await connection.OpenAsync();
        await using var command = new NpgsqlCommand(sql, connection);
        return await command.ExecuteScalarAsync();
    }

    private static async Task Execute(PostgreSqlContainer database, string sql)
    {
        await Scalar(database, sql);
    }
}
