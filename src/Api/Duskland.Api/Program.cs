using System.Text.Json.Serialization;
using Duskland.Api.ExceptionHandling;
using Duskland.Api.Modules.Products.Endpoints;
using Duskland.Api.Modules.Inventory.Endpoints;
using Duskland.Modules.Inventory;
using Duskland.Modules.Products;
using Scalar.AspNetCore;


var migrate = args.Contains("--migrate", StringComparer.Ordinal);
var hostArgs = args.Where(argument => argument != "--migrate").ToArray();
var builder = WebApplication.CreateBuilder(hostArgs);

// Migration failures are reported below without provider messages or connection details.
if (migrate)
    builder.Logging.AddFilter("Microsoft.EntityFrameworkCore", LogLevel.None);

var connectionString = builder.Configuration.GetConnectionString("ProductConnection")
    ?? throw new InvalidOperationException("Missing connection string");

ProductModules.RegisterModules(builder.Services, connectionString);
InventoryModules.RegisterModules(builder.Services, connectionString);

builder.Services.AddProblemDetails();
builder.Services.AddExceptionHandler<GlobalExceptionHandler>();
builder.Services.AddOpenApi(); 

builder.Services.ConfigureHttpJsonOptions(options =>
{
    options.SerializerOptions.Converters.Add(new JsonStringEnumConverter());
});

await using var app = builder.Build();

if (migrate)
{
    using var cancellation = new CancellationTokenSource();
    ConsoleCancelEventHandler cancel = (_, e) => { e.Cancel = true; cancellation.Cancel(); };
    Console.CancelKeyPress += cancel;
    using var termination = OperatingSystem.IsWindows() ? null : System.Runtime.InteropServices.PosixSignalRegistration.Create(
        System.Runtime.InteropServices.PosixSignal.SIGTERM, context =>
        {
            context.Cancel = true;
            cancellation.Cancel();
        });
    var module = "Products";
    try
    {
        app.Logger.LogInformation("Migrating {Module}", module);
        await ProductModules.MigrateAsync(app.Services, cancellation.Token);
        module = "Inventory";
        app.Logger.LogInformation("Migrating {Module}", module);
        await InventoryModules.MigrateAsync(app.Services, cancellation.Token);
        app.Logger.LogInformation("Migrations completed");
    }
    catch (Exception exception)
    {
        app.Logger.LogError("Migration failed in {Module} ({ErrorType})", module, exception.GetType().Name);
        Environment.ExitCode = 1;
    }
    finally
    {
        Console.CancelKeyPress -= cancel;
    }
    return;
}

app.UseExceptionHandler();


app.MapProductsEndpoints();
app.MapInventoryEndpoints();

app.MapGet("/health", async (CancellationToken cancellationToken) =>
{
    using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
    timeout.CancelAfter(TimeSpan.FromSeconds(3));
    try
    {
        await using var connection = new Npgsql.NpgsqlConnection(connectionString);
        await connection.OpenAsync(timeout.Token);
        await using var command = new Npgsql.NpgsqlCommand("SELECT 1", connection);
        await command.ExecuteScalarAsync(timeout.Token);
        return Results.Text("Healthy", statusCode: StatusCodes.Status200OK);
    }
    catch (Exception)
    {
        return Results.Text("Unhealthy", statusCode: StatusCodes.Status503ServiceUnavailable);
    }
});

app.MapOpenApi();
app.MapScalarApiReference(); 

app.Run();
