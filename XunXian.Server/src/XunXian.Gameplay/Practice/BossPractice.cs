using Server;
using XunXian.Persistence;

namespace XunXian.Gameplay.Practice;

public sealed record BossEntry(int TemplateId, string Name);

public sealed record BoostTier(string Name, int Power, int Health);

public static class BossPractice
{
    public static readonly IReadOnlyList<BossEntry> Bosses =
    [
        new(25870, "仙府长老"), new(14619, "如意洞蜈蚣统领"), new(12310, "猎苑披甲山猪王"),
        new(4503, "谛听"), new(14697, "千手圣君"), new(14693, "蝗虫大头领"),
        new(14575, "暴怒的蜘蛛统领"), new(6332, "邪恶金刚"), new(21027, "重锤龟将"),
        new(2918, "九幽灵蝎"), new(4240, "十方幻象"), new(4244, "十方幻象"),
        new(25636, "青鳍大王"), new(25635, "黑夜血狼"),
    ];

    public static readonly IReadOnlyList<BoostTier> Boosts =
    [
        new("原属性", 0, 0),
        new("强化", 5000, 100000),
        new("强力", 25000, 300000),
        new("速测", 160000, 2000000),
        new("随关强化", 5000, 2000000),
    ];

    public static int AutoTier => Boosts.Count - 1;

    public static int PowerAt(int tier, int stage)
    {
        if (tier != AutoTier) return Boosts[tier].Power;
        if (stage <= 1) return 5000;
        if (stage <= 4) return 12000;
        if (stage <= 8) return 45000;
        if (stage <= 12) return 90000;
        if (stage <= Bosses.Count) return 480000;
        throw new ArgumentOutOfRangeException(nameof(stage), "未知的挑战关卡");
    }

    public static int HealthAt(int tier, int stage) =>
        tier == AutoTier && stage >= 13 ? 6_000_000 : Boosts[tier].Health;

    public static byte[] BoostRole(byte[] blob, int tier, int stage = 1)
    {
        if (tier < 0 || tier >= Boosts.Count)
            throw new ArgumentOutOfRangeException(nameof(tier), "未知的挑战属性档位");
        if (tier == 0) return blob;

        int health = HealthAt(tier, stage);
        int power = PowerAt(tier, stage);
        var attrs = PlayerAttributes.Read(blob);
        var updates = new Dictionary<int, int>
        {
            [PlayerAttributeIds.Strength] = attrs.GetValueOrDefault(PlayerAttributeIds.Strength) + power,
            [PlayerAttributeIds.Constitution] = attrs.GetValueOrDefault(PlayerAttributeIds.Constitution) + health / 10,
            [PlayerAttributeIds.Spirit] = attrs.GetValueOrDefault(PlayerAttributeIds.Spirit) + power,
            [PlayerAttributeIds.Health] = attrs.GetValueOrDefault(PlayerAttributeIds.Health) + health,
        };
        if (attrs.GetValueOrDefault(PlayerAttributeIds.ResourceKind) != 2
            && attrs.GetValueOrDefault(PlayerAttributeIds.Career) != 10)
        {
            updates[PlayerAttributeIds.Mana] = attrs.GetValueOrDefault(PlayerAttributeIds.Mana) + power * 10;
        }
        return SavedPlayerState.UpdateAttributes(blob, updates);
    }
}

public sealed class BossRunState
{
    public int Stage { get; private set; }
    public int BoostTier { get; }
    public bool Cleared { get; private set; }

    public BossRunState(int startStage, int boostTier)
    {
        if (startStage < 1 || startStage > BossPractice.Bosses.Count)
            throw new ArgumentOutOfRangeException(nameof(startStage), "未知的挑战关卡");
        if (boostTier < 0 || boostTier >= BossPractice.Boosts.Count)
            throw new ArgumentOutOfRangeException(nameof(boostTier), "未知的挑战属性档位");
        Stage = startStage;
        BoostTier = boostTier;
    }

    public BossEntry CurrentBoss => BossPractice.Bosses[Stage - 1];

    public bool AdvanceOnDefeat()
    {
        if (Stage >= BossPractice.Bosses.Count)
        {
            Cleared = true;
            return false;
        }
        Stage++;
        return true;
    }
}
