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
        CancellationToken cancellationToken) =>
        RunAsync(sight, results => publish(results, cancellationToken), static (delivery, _) => delivery, cancellationToken);

    public Task RunAsync<TBatch>(double sight, Func<IReadOnlyList<WorldDelivery>, TBatch> prepare,
        Func<TBatch, CancellationToken, Task> send,
        CancellationToken cancellationToken)
    {
        if (Interlocked.CompareExchange(ref loopRunning, 1, 0) != 0)
            throw new InvalidOperationException("the world clock is already running");
        return RunLoopAsync(sight, prepare, send, cancellationToken);
    }

    private async Task RunLoopAsync<TBatch>(double sight, Func<IReadOnlyList<WorldDelivery>, TBatch> prepare,
        Func<TBatch, CancellationToken, Task> send, CancellationToken cancellationToken)
    {
        try
        {
            using var timer = new PeriodicTimer(TimeSpan.FromMilliseconds(WorldClock.StepMs));
            while (await timer.WaitForNextTickAsync(cancellationToken))
            {
                try
                {
                    TBatch batch;
                    lock (SyncRoot)
                    {
                        var results = StepFrame(Time, sight);
                        if (results.Count == 0) continue;
                        batch = prepare(results);
                    }
                    await send(batch, cancellationToken);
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
            player.ItemUse = null;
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
            if (storage.UsesDatabase)
            {
                double time = now();
                EnqueueAllOnlineCheckpoints(time);
                storage.EnqueueClock(ToTick(time));
            }
        }
        // Drain outside SyncRoot to preserve strict lock ordering (SyncRoot -> QueueLock -> StoreLock).
        storage.FlushPersistence();
        storage.CheckpointTime();
    }
}
