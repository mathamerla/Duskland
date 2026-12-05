namespace Duskland.Modules.Inventory.Contracts.Features.ExpireReservation.Command;

public record class ExpireReservationCommand(Guid StoreId, Guid ProductId, Guid ReservationId);
