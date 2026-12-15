namespace Server;

public sealed partial class SavedScene
{
    public void StartFury(SceneMember member,double first,double interval,int gain)
    {
        Check(member);
        member.Rage.StartFury(first,interval,gain);
    }

    public bool PollRage(SceneMember member, ushort actor, int career, double now, bool fighting,
        double sealUntil, Func<ulong> nextOperation, Func<ulong,int> capacity, Action<RageReceipt> publish)
    {
        Check(member);
        System.Runtime.ExceptionServices.ExceptionDispatchInfo? failure = null;
        bool complete = member.Rage.Poll(now,actor,career,fighting,sealUntil,delta =>
        {
            if (failure != null) return false;
            int amount = (int)Math.Clamp(delta,int.MinValue,int.MaxValue);
            var receipt = ChangeRage(member,Revision(member),nextOperation(),actor,amount,
                capacity(member.Id),id => capacity(id)>0);
            if (!receipt.Result.StartsWith("OK ",StringComparison.Ordinal)) return false;
            // Advance the committed deadline before reporting a notification failure.
            if (receipt.Attribute != null)
            {
                try { publish(receipt); }
                catch (Exception e) { failure = System.Runtime.ExceptionServices.ExceptionDispatchInfo.Capture(e); }
            }
            return true;
        });
        failure?.Throw();
        return complete;
    }
}
