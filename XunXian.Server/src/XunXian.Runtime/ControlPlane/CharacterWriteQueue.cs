using XunXian.Persistence;

namespace XunXian.Runtime.ControlPlane;

internal sealed class CharacterWriteQueue : IDisposable
{
    private readonly SqliteCharacterStore store;
    private readonly int maxBatchSize;
    private readonly Thread worker;
    private readonly object gate = new();
    private readonly Dictionary<ulong, CharacterCheckpoint> pending = [];
    private readonly HashSet<ulong> failed = [];
    private readonly HashSet<ulong> inFlight = [];
    private long? pendingClockTick;
    private bool clockInFlight;
    private bool stopping;
    private bool workerExited;
    private bool disposed;

    public CharacterWriteQueue(SqliteCharacterStore store, int maxBatchSize = 64)
    {
        ArgumentOutOfRangeException.ThrowIfNegativeOrZero(maxBatchSize);
        this.store = store;
        this.maxBatchSize = maxBatchSize;
        worker = new Thread(RunLoop) { IsBackground = true, Name = "CharacterWriteQueue" };
        worker.Start();
    }

    public void Enqueue(CharacterCheckpoint checkpoint)
    {
        lock (gate)
        {
            if (stopping || disposed) return;
            pending[checkpoint.Id] = checkpoint;
            failed.Remove(checkpoint.Id);
            Monitor.PulseAll(gate);
        }
    }

    public void EnqueueClock(long tick)
    {
        lock (gate)
        {
            if (stopping || disposed) return;
            pendingClockTick = pendingClockTick is long current ? Math.Max(current, tick) : tick;
            Monitor.PulseAll(gate);
        }
    }

    public void Invalidate(ulong id)
    {
        lock (gate) InvalidatePending(id);
    }

    public void WaitForIdle(ulong id)
    {
        lock (gate)
        {
            InvalidatePending(id);
            while (inFlight.Contains(id) && !workerExited) Monitor.Wait(gate);
        }
    }

    private void InvalidatePending(ulong id)
    {
        failed.Remove(id);
        if (pending.Remove(id)) Monitor.PulseAll(gate);
    }

    public ulong[] DrainFailed()
    {
        lock (gate)
        {
            if (failed.Count == 0) return [];
            var result = failed.ToArray();
            failed.Clear();
            return result;
        }
    }

    public void Flush()
    {
        lock (gate)
        {
            Monitor.PulseAll(gate);
            while ((pending.Count > 0 || pendingClockTick != null || inFlight.Count > 0 || clockInFlight)
                && !workerExited)
                Monitor.Wait(gate);
        }
    }

    public void Dispose()
    {
        lock (gate)
        {
            if (disposed) return;
            disposed = true;
            stopping = true;
            Monitor.PulseAll(gate);
        }

        if (Thread.CurrentThread != worker) worker.Join();
    }

    private bool IsStopping()
    {
        lock (gate) return stopping || disposed;
    }

    private void RunLoop()
    {
        try
        {
            while (true)
            {
                List<CharacterCheckpoint> batch;
                long? clock;
                lock (gate)
                {
                    while (pending.Count == 0 && pendingClockTick == null && !stopping) Monitor.Wait(gate);
                    if (pending.Count == 0 && pendingClockTick == null && stopping) break;

                    int count = Math.Min(pending.Count, maxBatchSize);
                    batch = new List<CharacterCheckpoint>(count);
                    foreach (var item in pending.Values)
                    {
                        batch.Add(item);
                        if (batch.Count == count) break;
                    }
                    foreach (var item in batch)
                    {
                        pending.Remove(item.Id);
                        inFlight.Add(item.Id);
                    }

                    clock = pendingClockTick;
                    pendingClockTick = null;
                    clockInFlight = clock != null;
                }

                List<ulong>? batchFailures = null;
                try
                {
                    var result = store.CommitCheckpoints(batch, clock);
                    foreach (var failure in result.Failed)
                    {
                        Console.Error.WriteLine($"Checkpoint failed for character {failure.Id}: {failure.Reason}");
                        (batchFailures ??= []).Add(failure.Id);
                    }
                }
                catch (ObjectDisposedException) when (IsStopping()) { }
                catch (Exception ex)
                {
                    Console.Error.WriteLine($"Checkpoint batch failed: {ex.Message}");
                    batchFailures = batch.Select(item => item.Id).ToList();
                }
                finally
                {
                    lock (gate)
                    {
                        foreach (var item in batch) inFlight.Remove(item.Id);
                        if (batchFailures != null && !stopping && !disposed)
                        {
                            foreach (ulong id in batchFailures)
                                if (!pending.ContainsKey(id)) failed.Add(id);
                        }
                        clockInFlight = false;
                        Monitor.PulseAll(gate);
                    }
                }
            }
        }
        finally
        {
            lock (gate)
            {
                workerExited = true;
                Monitor.PulseAll(gate);
            }
        }
    }
}
