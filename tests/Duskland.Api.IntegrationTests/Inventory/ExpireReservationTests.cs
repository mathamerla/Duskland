using Duskland.Api.IntegrationTests.Infrastructure;
using Duskland.BuildingBlocks.Domain.Exceptions;
using Duskland.BuildingBlocks.Infrastructure.Exceptions;
using Duskland.Modules.Inventory.Contracts.Features.ConfirmReservation;
using Duskland.Modules.Inventory.Contracts.Features.ConfirmReservation.Command;
using Duskland.Modules.Inventory.Contracts.Features.ExpireReservation;
using Duskland.Modules.Inventory.Contracts.Features.ExpireReservation.Command;
using Duskland.Modules.Inventory.Domain;
using Duskland.Modules.Inventory.Domain.Enums;
using Duskland.Modules.Inventory.Infrastructure.Context;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.DependencyInjection;

namespace Duskland.Api.IntegrationTests.Inventory;

public class ExpireReservationTests : IClassFixture<DusklandWebApplicationFactory>
{
    private readonly DusklandWebApplicationFactory _factory;

    public ExpireReservationTests(DusklandWebApplicationFactory factory)
    {
        _factory = factory;
        factory.ClearTable<StockReservation>();
        factory.ClearTable<Stock>();
    }

    [Theory]
    [InlineData(3)]
    [InlineData(7)]
    public async Task ExpireActiveReservationAfterExpiration_ReleasesStock(int reserved)
    {
        var reservation = await SeedAsync(reserved: reserved);

        Assert.True(await ExpireAsync(reservation));

        await AssertStateAsync(reservation, ReservationStatus.EXPIRED, 10, reserved - reservation.Quantity);
        var stock = Assert.Single(await _factory.GetTable<Stock>());
        Assert.NotEqual(reservation.Stock.Version, stock.Version);
    }

    [Theory]
    [InlineData(ReservationStatus.ACTIVE, false)]
    [InlineData(ReservationStatus.CONFIRMED, true)]
    [InlineData(ReservationStatus.RELEASED, true)]
    [InlineData(ReservationStatus.EXPIRED, true)]
    public async Task ExpireIneligibleReservation_DoesNotChangeAnything(ReservationStatus status, bool expired)
    {
        var reservation = await SeedAsync(status, expired);

        Assert.False(await ExpireAsync(reservation));

        await AssertStateAsync(reservation, status, 10, 7);
        Assert.Equal(reservation.Stock.Version, Assert.Single(await _factory.GetTable<Stock>()).Version);
    }

    [Theory]
    [InlineData("reservation")]
    [InlineData("store")]
    [InlineData("product")]
    public async Task ExpireNonexistentReservation_ReturnsFalse(string identifier)
    {
        var reservation = await SeedAsync();
        using var scope = _factory.Services.CreateScope();
        var handler = scope.ServiceProvider.GetRequiredService<IExpireReservationHandler>();

        Assert.False(await handler.Handle(new ExpireReservationCommand(
            identifier == "store" ? Guid.NewGuid() : reservation.StoreId,
            identifier == "product" ? Guid.NewGuid() : reservation.ProductId,
            identifier == "reservation" ? Guid.NewGuid() : reservation.Id), CancellationToken.None));

        await AssertStateAsync(reservation, ReservationStatus.ACTIVE, 10, 7);
        Assert.Equal(reservation.Stock.Version, Assert.Single(await _factory.GetTable<Stock>()).Version);
    }

    [Fact]
    public async Task ExpireReservationTwice_ReleasesStockOnlyOnce()
    {
        var reservation = await SeedAsync();
        Assert.True(await ExpireAsync(reservation));
        var version = Assert.Single(await _factory.GetTable<Stock>()).Version;

        Assert.False(await ExpireAsync(reservation));

        await AssertStateAsync(reservation, ReservationStatus.EXPIRED, 10, 4);
        Assert.Equal(version, Assert.Single(await _factory.GetTable<Stock>()).Version);
    }

    [Fact]
    public async Task ConcurrentExpiration_ExactlyOneSucceeds()
    {
        var reservation = await SeedAsync();
        var start = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        async Task<bool> RunAsync()
        {
            await start.Task;
            return await ExpireAsync(reservation);
        }
        var attempts = Enumerable.Range(0, 8).Select(_ => RunAsync()).ToArray();
        start.SetResult();

        var results = await Task.WhenAll(attempts);

        Assert.Single(results, result => result);
        await AssertStateAsync(reservation, ReservationStatus.EXPIRED, 10, 4);
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task ConcurrentConfirmationAndExpiration_OnlyOneSucceeds(bool expired)
    {
        var reservation = await SeedAsync(expired: expired);
        var start = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        async Task<bool> ConfirmAsync()
        {
            using var scope = _factory.Services.CreateScope();
            await start.Task;
            try
            {
                await scope.ServiceProvider.GetRequiredService<IConfirmReservationHandler>().Handle(
                    new ConfirmReservationCommand(reservation.StoreId, reservation.ProductId, reservation.Id), CancellationToken.None);
                return true;
            }
            catch (ConflictException)
            {
                return false;
            }
        }
        async Task<bool> ExpireAfterStartAsync()
        {
            await start.Task;
            return await ExpireAsync(reservation);
        }
        var confirmation = ConfirmAsync();
        var expiration = ExpireAfterStartAsync();
        start.SetResult();

        var results = await Task.WhenAll(confirmation, expiration);

        Assert.Single(results, result => result);
        await AssertStateAsync(reservation, results[0] ? ReservationStatus.CONFIRMED : ReservationStatus.EXPIRED,
            results[0] ? 7 : 10, 4);
    }

    [Theory]
    [InlineData(10, 2)]
    [InlineData(2, 7)]
    [InlineData(10, 11)]
    public async Task InconsistentStock_RollsBackEntireTransaction(int quantity, int reserved)
    {
        var reservation = await SeedAsync();
        using (var scope = _factory.Services.CreateScope())
        {
            var context = scope.ServiceProvider.GetRequiredService<InventoryDbContext>();
            await context.Stocks.Where(stock => stock.Id == reservation.StockId)
                .ExecuteUpdateAsync(update => update.SetProperty(stock => stock.Quantity, quantity)
                    .SetProperty(stock => stock.ReservedQuantity, reserved));
        }

        await Assert.ThrowsAsync<DomainException>(() => ExpireAsync(reservation));

        await AssertStateAsync(reservation, ReservationStatus.ACTIVE, quantity, reserved);
        Assert.Equal(reservation.Stock.Version, Assert.Single(await _factory.GetTable<Stock>()).Version);
    }

    private async Task<bool> ExpireAsync(StockReservation reservation)
    {
        using var scope = _factory.Services.CreateScope();
        return await scope.ServiceProvider.GetRequiredService<IExpireReservationHandler>().Handle(
            new ExpireReservationCommand(reservation.StoreId, reservation.ProductId, reservation.Id), CancellationToken.None);
    }

    private async Task<StockReservation> SeedAsync(ReservationStatus status = ReservationStatus.ACTIVE,
        bool expired = true, int reserved = 7)
    {
        var stock = Stock.Create(Guid.NewGuid(), Guid.NewGuid(), 10);
        typeof(Stock).GetProperty(nameof(Stock.ReservedQuantity))!.SetValue(stock, reserved);
        var reservation = StockReservation.Create(stock.ProductId, stock.StoreId, Guid.NewGuid(), stock, 3,
            DateTime.UtcNow.AddHours(1));
        typeof(StockReservation).GetProperty(nameof(StockReservation.Status))!.SetValue(reservation, status);
        if (expired)
            typeof(StockReservation).GetProperty(nameof(StockReservation.ExpirationDate))!
                .SetValue(reservation, DateTime.UtcNow.AddHours(-1));
        await _factory.InsertIntoTable([reservation]);
        return reservation;
    }

    private async Task AssertStateAsync(StockReservation original, ReservationStatus status, int quantity, int reserved)
    {
        var reservation = Assert.Single(await _factory.GetTable<StockReservation>());
        Assert.Equal(original.Id, reservation.Id);
        Assert.Equal(original.StockId, reservation.StockId);
        Assert.Equal(original.StoreId, reservation.StoreId);
        Assert.Equal(original.ProductId, reservation.ProductId);
        Assert.Equal(original.OrderId, reservation.OrderId);
        Assert.Equal(original.Quantity, reservation.Quantity);
        Assert.Equal(original.CreatedAt.Ticks / 10, reservation.CreatedAt.Ticks / 10);
        Assert.Equal(original.ExpirationDate.Ticks / 10, reservation.ExpirationDate.Ticks / 10);
        Assert.Equal(status, reservation.Status);
        var stock = Assert.Single(await _factory.GetTable<Stock>());
        Assert.Equal(original.StockId, stock.Id);
        Assert.Equal(original.StoreId, stock.StoreId);
        Assert.Equal(original.ProductId, stock.ProductId);
        Assert.Equal(quantity, stock.Quantity);
        Assert.Equal(reserved, stock.ReservedQuantity);
    }
}
