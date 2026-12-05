using Duskland.Modules.Inventory.Contracts.Features.ExpireReservation.Command;

namespace Duskland.Modules.Inventory.Contracts.Features.ExpireReservation;

public interface IExpireReservationHandler
{
    Task<bool> Handle(ExpireReservationCommand command, CancellationToken cancellationToken);
}
