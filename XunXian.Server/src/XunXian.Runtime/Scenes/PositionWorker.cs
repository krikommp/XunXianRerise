using XunXian.Core;
using XunXian.Gameplay.Skills;

namespace XunXian.Runtime.Scenes;

public sealed record PositionStepRequest(int ActorId, Vec3F Origin, Vec3F Target, float SpeedPerStep, double Epoch, int Frame);

public sealed record PositionStepResult(int ActorId, Vec3F Position, bool Arrived);

public sealed class PositionWorker
{
    private readonly Dictionary<int, SkillFlight> activeFlights = [];

    public PositionStepResult StartFlight(PositionStepRequest request)
    {
        var spec = new FlightSpec(request.SpeedPerStep, Interval: 1, Lifetime: 1000, RedirectOnArrival: false);
        var flight = spec.Start(request.Origin, request.Target, request.Epoch, request.Frame);
        activeFlights[request.ActorId] = flight;
        return new PositionStepResult(request.ActorId, flight.Position, flight.Pending);
    }

    public PositionStepResult? AdvanceFlight(int actorId, Vec3F target)
    {
        if (!activeFlights.TryGetValue(actorId, out var flight)) return null;
        bool arrived = flight.Advance(target);
        if (arrived) activeFlights.Remove(actorId);
        return new PositionStepResult(actorId, flight.Position, arrived);
    }
}
