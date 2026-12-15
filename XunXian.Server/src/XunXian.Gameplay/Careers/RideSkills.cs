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
        var row = RideTableRow.Read(manager, rideId);
        if (carActor is <= 0 or > 65535 || seat < 1 || seat > row.MaxSeats)
            throw new ArgumentException("missing mount or invalid seat");

        int connection = row.ConnectionId;
        if (seat > 1)
        {
            var links = row.PassengerLinks;
            if (links.Length > 0) connection = links[Math.Min(seat - 2, links.Length - 1)];
        }
        if (connection == 0) throw new ArgumentException("missing ride connection");

        var link = RideLinkRow.Read(manager, connection);
        var allowed = new HashSet<int>(link.AllowedRoles);
        if (petSlots != null)
        {
            if (petSlots.Count > 5 || petSlots.Any(s => s.SkillId is < 0 or > 65535 || s.Rank is < 0 or > 255))
                throw new ArgumentException("invalid car skill slots");
        }

        var studiedSet = row.HasStudiedFlag ? new HashSet<int>(studied ?? []) : null;
        return new RideSeat(rideId, carActor, seat, allowed, row.FixedSkills, studiedSet, petSlots, row.DismountOnHit);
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

    public int RejectionFor(int skillKey, int role, bool rideOwned) => Check(skillKey, role, rideOwned);
}
