namespace Server;

public sealed partial class World
{
    // Self-directed actions only. The original expression command remains a viewer query.
    public bool TrySelfExpression(ulong id, ulong generation, ExpressionDefinition definition,
        ExpressionContext context, long nowMs, uint seed = 0)
    {
        Require(!journal.Faulted, "world_io");
        var actor = Member(id, generation);
        return actor.Expressions.Apply(definition, context, actor.Threats.Count != 0, nowMs, seed);
    }

    // Use only a trusted save for the current character, never client-supplied flags.
    public bool TrySavedExpression(ulong id, ulong generation, ExpressionDefinition definition,
        SaveDocument save, long nowMs, bool busy = false, uint seed = 0)
    {
        Require(!journal.Faulted, "world_io");
        var actor = Member(id, generation);
        if (save.Scalar(4) is not ulong character || character != actor.Id ||
            save.Scalar(5) is not ulong account || account != actor.Account) return false;
        var context = new ExpressionContext(save.Cells(10).GetValueOrDefault(7),
            SavedPlayerState.UnlockedFlags(save), busy);
        return TrySelfExpression(id, generation, definition, context, nowMs, seed);
    }

    public ExpressionSnapshot[] VisibleExpressions(ulong id, ulong generation, long nowMs)
    {
        Require(!journal.Faulted, "world_io");
        return Visible(Member(id, generation), true).Select(a => a.Expressions.Snapshot(a.Id, nowMs)).ToArray();
    }
}
