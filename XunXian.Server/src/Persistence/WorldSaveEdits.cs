namespace Server;

public sealed partial class World
{
    private readonly Func<ulong,byte[]>? loadSeed;
    private readonly Dictionary<ulong,byte[]> editedSaves = [];

    internal string EditSave(ulong id, ulong generation, ulong revision, ulong operation, FormattableString change, PortalRules? portal = null, RecoveryEdit? recovery = null, Func<ushort,int>? stackLimit = null, EquipmentEdit? equipment = null,
        Func<byte[],RageChange?>? rage = null, Func<byte[],byte[]>? appendDelta = null)
    {
        if (journal.Faulted) return "ERR world_io";
        string command = FormattableString.Invariant($"save-edit {id} {generation} {revision} {operation} ") + FormattableString.Invariant(change);
        try { return ApplySaveEdit(command.Split(' '), command, portal, recovery, stackLimit, equipment, rage, appendDelta); }
        catch (InvalidOperationException e) { return "ERR " + e.Message; }
        catch (InvalidDataException e) { return "ERR " + e.Message; }
        catch (IOException) { return "ERR world_io"; }
    }

    private string ApplySaveEdit(string[] w, string? liveCommand = null, PortalRules? portal = null, RecoveryEdit? recovery = null, Func<ushort,int>? stackLimit = null, EquipmentEdit? equipment = null,
        Func<byte[],RageChange?>? rage = null, Func<byte[],byte[]>? appendDelta = null)
    {
        var actor = Member(L(w[1]),L(w[2]));
        var revision = L(w[3]);
        var key = (false,L(w[4]));
        // Derived limits belong to the journal, not the identity of a retry.
        string signature = $"save-edit {revision} " + (w[5] switch
        {
            "relive" => "relive",
            "loot" => string.Join(' ',w[5..7]),
            "cast" => string.Join(' ',w[5..8]),
            "equip" => string.Join(' ',w[5..8]),
            "bag-move" => string.Join(' ',w[5..9]),
            "recover" => string.Join(' ',w[5..14]),
            _ => string.Join(' ',w[5..])
        });
        if (actor.Receipts.TryGetValue(key,out var prior))
        {
            Require(prior.Command == signature,"world:OperationConflict");
            return prior.Result;
        }
        Require(revision == actor.Revision,"world:RevisionConflict");
        Require(revision < ulong.MaxValue,"world:CounterExhausted");
        var current = editedSaves.TryGetValue(actor.Id,out var blob) ? blob : loadSeed!(actor.Id);
        if (portal != null)
        {
            var limits = portal.Resolve(current);
            liveCommand += FormattableString.Invariant($" {limits.Level} {limits.Health} {limits.Mana} {limits.Stamina}");
            w = liveCommand.Split(' ');
        }
        if (recovery != null)
        {
            var delta = recovery.Resolve(current);
            if (delta.Length == 0 && recovery.AvailablePackets.HasValue) return "OK unchanged";
            liveCommand += delta;
            w = liveCommand.Split(' ');
        }
        if (equipment != null)
        {
            liveCommand += " " + equipment.Resolve(current);
            w = liveCommand.Split(' ');
        }
        RageChange? appliedRage = null;
        if (rage != null)
        {
            appliedRage = rage(current);
            if (appliedRage == null) return "ERR rage_capacity";
            if (appliedRage.Attribute == null) return "OK unchanged";
        }
        if (appendDelta != null)
        {
            liveCommand += " " + SaveDelta.Encode(current,appendDelta(current));
            w = liveCommand.Split(' ');
        }
        int usedLimit = 0;
        var updated = w switch
        {
            [_,_,_,_,_,"cast",_,_,var payment] => SaveDelta.Append(current,SaveDelta.Decode(payment)),
            [_,_,_,_,_,"loot",_,var encoded] => SaveDelta.Append(current,SaveDelta.Decode(encoded)),
            [_,_,_,_,_,"equip",_,_,var group] => EquipmentEdit.Replay(current,group),
            [_,_,_,_,_,"rage",var autoId,var amount] => appliedRage?.Save ?? RageChange.Apply(current,U(autoId),I(amount),2)!.Save,
            [_,_,_,_,_,"recover", ..] => RecoveryEdit.Replay(current,w[14..]),
            [_,_,_,_,_,"relive",var level,var health,var mana,var stamina] =>
                RevivalLocation.Relive(current, _ => (I(health),I(mana),I(stamina)), new HashSet<int>{I(level)}).Save,
            [_,_,_,_,_,"quest",var quest,var status] => SavedQuests.UpdateStatus(current,I(quest),I(status)),
            [_,_,_,_,_,"quest-add",var quest,var uid,var timeout] => SavedQuests.AppendUnit(current,I(quest),L(uid),I(timeout)),
            [_,_,_,_,_,"quest-progress",var quest,var slot,var value] => SavedScene.ApplyQuestProgress(current,I(quest),I(slot),I(value)),
            [_,_,_,_,_,"quest-remove",var quest] => SavedQuests.RemoveUnit(current,I(quest)),
            [_,_,_,_,_,"skill",var skill,var rank] => SavedScene.ApplySkill(current,I(skill),I(rank)),
            [_,_,_,_,_,"bag-move",var source,var destination,var quantity] when stackLimit != null =>
                SavedInventory.Move(current,U(source),U(destination),U(quantity),template => usedLimit = stackLimit(template))?.Blob
                    ?? throw Error("world:InvalidInventoryMove"),
            [_,_,_,_,_,"item" or "bag-move",var source,var destination,var quantity,var limit] =>
                SavedInventory.Move(current,U(source),U(destination),I(quantity),_ => I(limit))?.Blob
                    ?? throw Error("world:InvalidInventoryMove"),
            _ => throw Error()
        };
        SaveDocument.Parse(updated);
        if (stackLimit != null) liveCommand += FormattableString.Invariant($" {usedLimit}");
        if (liveCommand != null) journal.Append(liveCommand);
        editedSaves[actor.Id] = updated;
        string result = $"OK {++actor.Revision}";
        actor.Receipts.Add(key,(signature,result));
        return result;
    }
}
