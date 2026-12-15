using XunXian.Resources.Tables;

namespace XunXian.Gameplay.Careers;

public sealed record RideSeat(
    int RideId,
    int CarActor,
    int Seat,
    IReadOnlySet<int> AllowedRoles,
    IReadOnlyList<int> FixedSkills,
    IReadOnlySet<int>? StudiedSkills,
    IReadOnlyList<(int SkillId, int Rank)>? PetSlots,
    bool DismountOnHit)
{
    public static RideSeat Attach(
        TableManager manager,
        int rideId,
        int carActor,
        int seat,
        IReadOnlyList<(int SkillId, int Rank)>? petSlots = null,
        IEnumerable<int>? studied = null)
    {
        var row = manager.Table(85).Row(rideId).Cells;
        int maxSeat = TableReader.ParseInt(string.IsNullOrWhiteSpace(row[6]) ? "0" : row[6]);
        if (carActor is <= 0 or > 65535 || seat < 1 || seat > maxSeat)
            throw new ArgumentException("missing mount or invalid seat");

        int connection = TableReader.ParseInt(string.IsNullOrWhiteSpace(row[4]) ? "0" : row[4]);
        if (seat > 1 && !string.IsNullOrWhiteSpace(row[5]))
        {
            var links = ParseInts(row[5]);
            if (links.Length > 0) connection = links[Math.Min(seat - 2, links.Length - 1)];
        }
        if (connection == 0) throw new ArgumentException("missing ride connection");

        var link = manager.Table(84).Row(connection).Cells;
        var allowed = string.IsNullOrWhiteSpace(link[18]) ? new HashSet<int>() : new HashSet<int>(ParseInts(link[18]));
        if (petSlots != null)
        {
            if (petSlots.Count > 5 || petSlots.Any(s => s.SkillId is < 0 or > 65535 || s.Rank is < 0 or > 255))
                throw new ArgumentException("invalid car skill slots");
        }

        var fixedSkills = new List<int>();
        for (int i = 0; i < 10 && 16 + i < row.Length; i++)
        {
            string val = row[16 + i];
            if (string.IsNullOrWhiteSpace(val) && i > 0) break;
            int id = TableReader.ParseInt(string.IsNullOrWhiteSpace(val) ? "0" : val);
            if (id != 0) fixedSkills.Add(id);
        }

        bool hasStudied = row.Length > 36 && TableReader.ParseInt(string.IsNullOrWhiteSpace(row[36]) ? "0" : row[36]) != 0;
        var studiedSet = hasStudied ? new HashSet<int>(studied ?? []) : null;
        return new RideSeat(rideId, carActor, seat, allowed, fixedSkills, studiedSet, petSlots, row[8] == "1");
    }

    public int Check(int key, int role, bool rideOwned)
    {
        if (role <= 9)
            return role == 0 || AllowedRoles.Contains(role) ? 0 : 0x1B5;
        if (role > 18 || Seat != role - 9)
            return 0x37B;
        if (rideOwned)
        {
            if (StudiedSkills != null)
                return StudiedSkills.Contains(key) ? 0 : 1;
            return FixedSkills.Contains(key) ? 0 : 0x37B;
        }
        if (PetSlots == null) return 0x37A;
        foreach (var (skill, rank) in PetSlots)
        {
            if (skill == key) return rank > 0 ? 0 : 0x37B;
        }
        return 0x37B;
    }

    private static int[] ParseInts(string raw)
    {
        var val = TableReader.TypedValue(raw, 4);
        if (val is int[] ints) return ints;
        if (val is object?[] objs) return objs.Select(Convert.ToInt32).ToArray();
        return [];
    }
}
