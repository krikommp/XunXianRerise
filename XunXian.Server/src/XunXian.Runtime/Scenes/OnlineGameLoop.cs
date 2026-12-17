using Server;

namespace XunXian.Runtime.Scenes;

public sealed partial class OnlineGame
{
    private readonly GameplayRuntime? gameplay;
    private int loopRunning;

    // Hosts share this lock when binding sessions and queuing the results of world commands.
    public Lock SyncRoot { get; } = new();
    public double DisconnectRetentionSeconds { get; init; } = 60;

    public Task RunAsync(double sight, Func<IReadOnlyList<WorldDelivery>, CancellationToken, Task> publish,
        CancellationToken cancellationToken)
    {
        if (Interlocked.CompareExchange(ref loopRunning, 1, 0) != 0)
            throw new InvalidOperationException("the world clock is already running");
        return RunLoopAsync(sight, publish, cancellationToken);
    }

    private async Task RunLoopAsync(double sight, Func<IReadOnlyList<WorldDelivery>, CancellationToken, Task> publish,
        CancellationToken cancellationToken)
    {
        try
        {
            using var timer = new PeriodicTimer(TimeSpan.FromMilliseconds(WorldClock.StepMs));
            while (await timer.WaitForNextTickAsync(cancellationToken))
            {
                try
                {
                    Task delivery;
                    lock (SyncRoot)
                    {
                        var results = StepFrame(Time, sight);
                        // Queue the results before processing another command. I/O completes outside the lock.
                        delivery = results.Count == 0 ? Task.CompletedTask : publish(results, cancellationToken);
                    }
                    await delivery;
                }
                catch (Exception error) when (!cancellationToken.IsCancellationRequested)
                {
                    Console.Error.WriteLine($"WORLD LOOP ERROR: {error}");
                }
            }
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested) { }
        finally { Volatile.Write(ref loopRunning, 0); }
    }

    public IReadOnlyList<WorldDelivery> Step(double time, double sight)
    {
        lock (SyncRoot)
        {
            if (Volatile.Read(ref loopRunning) != 0)
                throw new InvalidOperationException("the world clock is already running");
            return StepFrame(time, sight);
        }
    }

    public IReadOnlyList<WorldDelivery> Disconnect(OnlinePlayer player, long epoch, bool interrupted)
    {
        lock (SyncRoot)
        {
            if (!Registered(player) || player.SessionEpoch != epoch) return [];
            if (interrupted || player.InFight)
            {
                Hold(player, DisconnectRetentionSeconds);
                return [];
            }
            try { SaveSession(player); }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or InvalidDataException)
            {
                Hold(player, 1);
                Console.Error.WriteLine($"Disconnect save failed for character {player.CharacterId}: {error.Message}");
                return [];
            }
            return Leave(player);
        }
    }

    public void Shutdown()
    {
        lock (SyncRoot)
        {
            ExpireDisconnected(double.PositiveInfinity);
            storage.CheckpointTime();
        }
    }
}
