using XunXian.Core;
using Server;
using XunXian.Gameplay.Skills;
using XunXian.Persistence;
using XunXian.Protocol;
using XunXian.Runtime.ControlPlane;

namespace XunXian.Runtime.Scenes;

public enum PartyLootMode { Free, RoundRobin, Leader, Roll }
public sealed record CareerExperienceBonus(int[] Careers, int Percent);
public sealed record KillExperienceRule(int Template, int BaseExperience, float Range, int MaxLevelGap,
    int PartyBonusPercent = 0, CareerExperienceBonus[]? Combinations = null);

public sealed class OnlineParties(OfflineControlPlane storage)
{
    private sealed class Party(ulong leader, ulong[] members, PartyLootMode mode)
    {
        public ulong Leader = leader;
        public ulong[] Members = members;
        public PartyLootMode Mode = mode;
        public int Next;
    }

    internal sealed class Claim(ulong leader, PartyLootMode mode, ulong[] qualified, double deadline)
    {
        public ulong Leader { get; } = leader;
        public PartyLootMode Mode { get; } = mode;
        public ulong[] Qualified { get; } = qualified;
        public double Deadline { get; } = deadline;
        public Dictionary<ulong, int> Rolls { get; } = [];
    }

    private readonly Dictionary<ulong, Party> memberships = [];
    private IReadOnlyDictionary<int, KillExperienceRule> experience = new Dictionary<int, KillExperienceRule>();
    public double RollSeconds { get; set; } = 10;

    public void SetParty(ulong leader, IEnumerable<ulong> members, PartyLootMode mode)
    {
        var group = members.Prepend(leader).Distinct().ToArray();
        var previous = memberships.GetValueOrDefault(leader);
        if (leader == 0 || group.Contains(0UL) || !Enum.IsDefined(mode) ||
            (previous != null && previous.Leader != leader) ||
            group.Any(member => memberships.TryGetValue(member, out var other) && other != previous))
            throw new InvalidOperationException("invalid party membership");
        if (previous != null)
            foreach (ulong member in previous.Members) memberships.Remove(member);
        var party = new Party(leader, group, mode);
        foreach (ulong member in group) memberships.Add(member, party);
    }

    public void ConfigureExperience(IEnumerable<KillExperienceRule> rules)
    {
        var values = rules.ToDictionary(rule => rule.Template);
        if (values.Values.Any(rule => rule.Template <= 0 || rule.BaseExperience < 0 || !float.IsFinite(rule.Range) ||
            rule.Range <= 0 || rule.MaxLevelGap < 0 || rule.PartyBonusPercent < 0 ||
            (rule.Combinations ?? []).Any(combo => combo.Percent < 0 || combo.Careers.Length == 0 ||
                combo.Careers.Any(career => career <= 0) || combo.Careers.Distinct().Count() != combo.Careers.Length) ||
            (rule.Combinations ?? []).Select(combo => string.Join(',', combo.Careers.Order())).Distinct().Count() !=
                (rule.Combinations?.Length ?? 0)))
            throw new InvalidDataException("invalid experience configuration");
        experience = values;
    }

    internal OnlinePlayer[] Members(OnlinePlayer winner, OnlineNpc npc, IReadOnlyCollection<OnlinePlayer> players)
    {
        if (!memberships.TryGetValue(winner.CharacterId, out var party)) return [winner];
        return players.Where(player => player.InWorld && player.CombatHealth > 0 && player.SceneId == npc.SceneId &&
            player.GzsIndex == npc.Line && party.Members.Contains(player.CharacterId)).ToArray();
    }

    internal void AssignInitial(OnlineNpc npc, OnlinePlayer winner, OnlinePlayer[] eligible, double now)
    {
        if (npc.Drops.Length == 0 || !memberships.TryGetValue(winner.CharacterId, out var party)) return;
        var ids = eligible.Select(player => player.CharacterId).ToHashSet();
        if (ids.Count == 0) return;
        npc.PartyClaim = new(party.Leader, party.Mode, party.Members.Where(ids.Contains).ToArray(), now + RollSeconds);
        npc.Owner = null;
        if (party.Mode != PartyLootMode.RoundRobin) return;
        for (int offset = 0; offset < party.Members.Length; offset++)
        {
            int index = (party.Next + offset) % party.Members.Length;
            var member = party.Members[index];
            if (!ids.Contains(member)) continue;
            npc.Owner = member;
            party.Next = (index + 1) % party.Members.Length;
            break;
        }
    }

    internal static bool MayInspect(OnlineNpc npc, ulong member) => npc.Owner == member ||
        npc.Owner == null && npc.PartyClaim is { Mode: PartyLootMode.Free } free && free.Qualified.Contains(member);

    internal static bool Assign(OnlineNpc npc, ulong leader, ulong recipient)
    {
        if (npc.Owner != null || npc.PartyClaim is not { Mode: PartyLootMode.Leader } claim ||
            claim.Leader != leader || !claim.Qualified.Contains(recipient) || npc.Drops.Length == 0 || npc.CorpseRemoved) return false;
        npc.Owner = recipient;
        return true;
    }

    internal static bool Roll(OnlineNpc npc, ulong member, double now, Func<int, int> draw)
    {
        if (npc.Owner != null || npc.PartyClaim is not { Mode: PartyLootMode.Roll } claim ||
            claim.Deadline <= now || !claim.Qualified.Contains(member) || claim.Rolls.ContainsKey(member)) return false;
        claim.Rolls.Add(member, draw(100) + 1);
        return true;
    }

    internal static ulong? ResolveRoll(OnlineNpc npc, double now)
    {
        if (npc.Owner != null || npc.PartyClaim is not { Mode: PartyLootMode.Roll } claim || claim.Rolls.Count == 0 ||
            claim.Rolls.Count < claim.Qualified.Length && claim.Deadline > now) return null;
        return npc.Owner = claim.Rolls.OrderByDescending(entry => entry.Value).ThenBy(entry => entry.Key).First().Key;
    }

    internal void GrantExperience(OnlineNpc npc, OnlinePlayer[] participants, List<WorldDelivery> deliveries)
    {
        if (!experience.TryGetValue(npc.TemplateId, out var rule) || rule.BaseExperience == 0) return;
        var eligible = participants.Where(player => player.CombatHealth > 0 &&
                Math.Abs((long)player.Appearance.Level - npc.Level) <= rule.MaxLevelGap &&
                Vec3F.DistanceXZ(player.Position, npc.Position) <= rule.Range)
            .OrderBy(player => player.CharacterId).ToArray();
        if (eligible.Length == 0) return;
        var careers = eligible.Select(player => player.Appearance.Career).ToHashSet();
        long bonus = eligible.Length > 1 ? rule.PartyBonusPercent +
            (rule.Combinations ?? []).Where(combo => combo.Careers.All(careers.Contains)).Sum(combo => (long)combo.Percent) : 0;
        long shared = checked(rule.BaseExperience * (100L + bonus) / 100L);
        for (int index = 0; index < eligible.Length; index++)
        {
            var player = eligible[index];
            try
            {
                long amount = shared / eligible.Length + (index < shared % eligible.Length ? 1 : 0);
                if (amount == 0 || storage.ReadCharacter(player.AccountId, player.CharacterId) is not { } snapshot) continue;
                var save = storage.Materialize(snapshot);
                int total = checked((int)(PlayerAttributes.Read(save).GetValueOrDefault(PlayerAttributeIds.Experience) + amount));
                var updated = SavedPlayerState.UpdateAttributes(save, new Dictionary<int, int> { [PlayerAttributeIds.Experience] = total });
                storage.UpdateCharacter(snapshot, updated);
                deliveries.Add(new(player, new PlayerAttribute(PlayerAttributeIds.Experience, total)));
            }
            catch (Exception error) when (error is IOException or InvalidDataException or UnauthorizedAccessException or OverflowException)
            { Console.Error.WriteLine($"Kill experience failed for character {player.CharacterId}: {error.Message}"); }
        }
    }
}
