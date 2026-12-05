using Duskland.BuildingBlocks.Domain.Exceptions;
using Duskland.Modules.Inventory.Contracts.Features.ExpireReservation;
using Duskland.Modules.Inventory.Contracts.Features.ExpireReservation.Command;
using Duskland.Modules.Inventory.Domain;
using Duskland.Modules.Inventory.Domain.Enums;
using Duskland.Modules.Inventory.Infrastructure.Context;
using Microsoft.EntityFrameworkCore;

namespace Duskland.Modules.Inventory.Features.ExpireReservation;

internal class ExpireReservationHandler(InventoryDbContext context) : IExpireReservationHandler
{
    public async Task<bool> Handle(ExpireReservationCommand command, CancellationToken cancellationToken)
    {
        await using var transaction = await context.Database.BeginTransactionAsync(cancellationToken);

        var reservations = Reservations(command);

        var updatedReservations = await ExpireReservations(reservations, cancellationToken);

        if (updatedReservations == 0)
        {
            return false;
        }

        var reservation = await reservations.AsNoTracking().SingleAsync(cancellationToken);
        
        var updatedStocks = await ReleaseStock(command, reservation, cancellationToken);

        if (updatedStocks == 0)
        {
            throw new DomainException($"Stock for product {command.ProductId} and store {command.StoreId} does not have enough quantity or reservation to process request");
        }

        await transaction.CommitAsync(cancellationToken);

        return true;
    }

    private Task<int> ReleaseStock(ExpireReservationCommand command, StockReservation reservation, CancellationToken cancellationToken)
    {
        return context.Stocks
            .Where(stock => stock.Id == reservation.StockId &&
                stock.StoreId == command.StoreId && stock.ProductId == command.ProductId)
            .Where(stock => stock.ReservedQuantity >= reservation.Quantity &&
                stock.Quantity >= stock.ReservedQuantity)
            .ExecuteUpdateAsync(update => update
                .SetProperty(stock => stock.ReservedQuantity, stock => stock.ReservedQuantity - reservation.Quantity)
                .SetProperty(stock => stock.Version, stock => Guid.NewGuid()), cancellationToken);
    }

    private static Task<int> ExpireReservations(IQueryable<StockReservation> reservations, CancellationToken cancellationToken)
    {
        return reservations
            .Where(reservation => reservation.Status == ReservationStatus.ACTIVE &&
                reservation.ExpirationDate <= InventoryDbContext.ClockTimestamp())
            .ExecuteUpdateAsync(update => update.SetProperty(reservation => reservation.Status,
                ReservationStatus.EXPIRED), cancellationToken);
    }

    private IQueryable<StockReservation> Reservations(ExpireReservationCommand command)
    {
        return context.StockReservations.Where(reservation =>
            reservation.Id == command.ReservationId &&
            reservation.StoreId == command.StoreId &&
            reservation.ProductId == command.ProductId);
    }
}
