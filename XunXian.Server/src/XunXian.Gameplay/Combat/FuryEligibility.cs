namespace Server;

// On-foot starter requirements for 2035. Evaluate against the latest save at payment time.
public sealed class FuryEligibility(IReadOnlySet<int> levels, Func<int,int,IReadOnlyList<string>?> row)
{
    static int[] Ids(string? text) => string.IsNullOrWhiteSpace(text) ? [] : text.Trim().Split('*')
        .Select(s=>KeyIndex.Decimal(s) is int id && id>0 ? id : throw new InvalidDataException("invalid starter id")).ToArray();

    public bool Allows(byte[] save) => Allows(save,FurySkill.Id,1,190,FurySkill.Id,null);

    internal bool Allows(byte[] save,int skill,int maxRank,int table,int baseSkill,int? requiredCareer)
    {
        var a = SaveDocument.Parse(save).Cells(10);
        if (!levels.Contains(a.GetValueOrDefault(1)) || a.GetValueOrDefault(7)<=0) return false;
        var rank=SavedSkills.ReadPlayerSkills(save).GetValueOrDefault(skill);
        if(rank<1 || rank>maxRank || (skill==FurySkill.Id && a.GetValueOrDefault(8)<0)) return false;
        int career = a.GetValueOrDefault(42);
        if (career is <1 or >10 || (requiredCareer.HasValue && career!=requiredCareer)) return false;
        var profession = row(153,career);
        if (!Ids(profession?.ElementAtOrDefault(13)).Contains(baseSkill)) return false;
        var raw = row(table,baseSkill)?.ElementAtOrDefault(10);
        int flags = KeyIndex.Decimal(raw ?? "") ?? throw new InvalidDataException("missing fury equipment flags");
        if ((flags & 3072)==0) return true;
        Dictionary<int,int> required = [];
        foreach(int id in Ids(profession?.ElementAtOrDefault(12)))
        {
            var category = row(41,id)?.ElementAtOrDefault(2);
            int kind = KeyIndex.Decimal(category ?? "") ?? throw new InvalidDataException("missing starter category");
            if (kind is 100 or 101) required[1710+kind]=id;
        }
        var units = SavedInventory.Read(save).Units.Values;
        foreach(var (slot,mask) in new[]{(1810,1024),(1811,2048)})
        {
            if ((flags & mask)==0) continue;
            if (!required.TryGetValue(slot,out int expected)) throw new InvalidDataException("missing starter slot");
            var item = units.SingleOrDefault(u=>u.Position==slot);
            if (item==null || slot==1810 && !EquipmentRuntime.HasWear(item)) return false;
            if (item.Template==expected) continue;
            if (slot!=1810) return false;
            var cells = row(41,item.Template);
            if (cells is not { Count: >33 } || cells[2]!="100" || !EquipmentRuntime.Eligible(cells,a)) return false;
        }
        return true;
    }
}
