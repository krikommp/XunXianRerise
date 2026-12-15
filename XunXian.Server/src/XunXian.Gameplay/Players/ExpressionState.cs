namespace Server;

// Decoded, server-owned inputs. Busy includes movement, pending casts and item feedback.
public readonly record struct ExpressionContext(int Health, IReadOnlySet<int> Flags, bool Busy = false);
public abstract record ExpressionDefinition(int Unlock);
public sealed record IdleExpression(int Unlock, IReadOnlyList<int> Parameters) : ExpressionDefinition(Unlock);
public sealed record SocialExpression(int Unlock, int Skill, int DurationSteps) : ExpressionDefinition(Unlock);
public sealed record SocialPlayback(int Skill, uint Seed, long EndsAtMs);
public sealed record ExpressionSnapshot(ulong Actor, IReadOnlyList<int>? Idle, SocialPlayback? Social);

internal sealed class ExpressionState
{
    private IReadOnlyList<int>? idle;
    private SocialPlayback? social;

    private void Expire(long nowMs)
    {
        if (social != null && nowMs >= social.EndsAtMs) social = null;
    }

    public ExpressionSnapshot Snapshot(ulong id, long nowMs)
    {
        Expire(nowMs);
        return new(id, idle, social);
    }

    public bool Apply(ExpressionDefinition action, ExpressionContext context, bool fighting, long nowMs, uint seed)
    {
        Expire(nowMs);
        if (context.Busy || context.Health <= 0 || social != null ||
            (action.Unlock != 0 && !context.Flags.Contains(action.Unlock))) return false;
        switch (action)
        {
            case IdleExpression pose when !fighting && pose.Parameters.Count >= 4:
                idle = idle != null && idle.Take(4).SequenceEqual(pose.Parameters.Take(4))
                    ? null : Array.AsReadOnly(pose.Parameters.ToArray());
                return true;
            case SocialExpression gesture when gesture.DurationSteps > 0:
                social = new(gesture.Skill, seed, checked(nowMs + 40L * gesture.DurationSteps));
                if (!fighting) idle = null;
                return true;
            default: return false;
        }
    }

    public void Interrupt() => social = null;
}
