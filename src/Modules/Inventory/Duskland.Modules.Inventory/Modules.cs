using Duskland.Modules.Inventory.Infrastructure.Context;
using Duskland.Modules.Inventory.Contracts.Features.CreateStock;
using Duskland.Modules.Inventory.Features.CreateStock;
using EntityFramework.Exceptions.PostgreSQL;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.DependencyInjection;
using Duskland.Modules.Inventory.Features.GetStock;
using Duskland.Modules.Inventory.Contracts.Features.GetStock;
using Duskland.Modules.Inventory.Features.AddStock;
using Duskland.Modules.Inventory.Contracts.Features.AddStock;
using Duskland.Modules.Inventory.Contracts.Features.RemoveStock;
using Duskland.Modules.Inventory.Features.RemoveStock;
using Duskland.Modules.Inventory.Contracts.Features.SetQuantity;
using Duskland.Modules.Inventory.Features.SetQuantity;
using Duskland.Modules.Inventory.Contracts.Features.CreateReservation;
using Duskland.Modules.Inventory.Features.CreateReservation;
using Duskland.Modules.Inventory.Contracts.Features.ReleaseReservation;
using Duskland.Modules.Inventory.Features.ReleaseReservation;
using Duskland.Modules.Inventory.Contracts.Features.ConfirmReservation;
using Duskland.Modules.Inventory.Features.ConfirmReservation;

using Duskland.Modules.Inventory.Contracts.Features.ExpireReservation;
using Duskland.Modules.Inventory.Features.ExpireReservation;

namespace Duskland.Modules.Inventory;

public static class InventoryModules
{
    public static IServiceCollection RegisterModules(this IServiceCollection services, string connectionString)
    {
         services.AddDbContext<InventoryDbContext>(options =>
            options.UseNpgsql(connectionString, 
                x => x.MigrationsHistoryTable("__EFMigrationsHistory", InventoryDbContext.SCHEMA)  
            ).UseExceptionProcessor()
        ); 

        services.AddScoped<ICreateStockHandler, CreateStockHandler>();
        services.AddScoped<IGetStockHandler, GetStockHandler>();
        services.AddScoped<IAddStockHandler, AddStockHandler>();
        services.AddScoped<IRemoveStockHandler, RemoveStockHandler>();
        services.AddScoped<ISetQuantityHandler, SetQuantityHandler>();
        services.AddScoped<ICreateReservationHandler, CreateReservationHandler>();
        services.AddScoped<IReleaseReservationHandler, ReleaseReservationHandler>();
        services.AddScoped<IConfirmReservationHandler, ConfirmReservationHandler>();

        services.AddScoped<IExpireReservationHandler, ExpireReservationHandler>();

        return services;
    }

    public static async Task MigrateAsync(IServiceProvider services, CancellationToken cancellationToken = default)
    {
        await using var scope = services.CreateAsyncScope();
        var context = scope.ServiceProvider.GetRequiredService<InventoryDbContext>();
        await context.Database.MigrateAsync(cancellationToken);
    }
}
