using XunXian.Gateway.Transport;
using XunXian.Protocol;
namespace Server;

// Golden bytes from AST-selected TrialCombat.recover (trial_combat.py), its original
// stat, equipment and packet helpers, and player_save_codec. Saves and rows are synthetic.
static class RecoveryParityTests
{
    static readonly RecoveryRules Rules = new(new HashSet<int> { 7, 8 }, Row);

    static string[]? Row(int table, int key)
    {
        if (table == 33 && key == 7) return ["", "", "", "7", "3", "11", "5"];
        if (table == 33 && key == 8) return ["", "", "", "0", "0", "0", "0"];
        if (table != 41 || key != 321) return null;
        var cells = Enumerable.Repeat("", 43).ToArray();
        cells[2] = "100";
        cells[21] = "14";
        cells[23] = "20";
        cells[24] = "8";
        return cells;
    }

    // Level 7, body/spirit/toughness 23/14/87, HP 41, mana 22, stamina 3, cell 25 at 11/210.
    const string Base =
        "000B000B00200A00220807000000230814170000000E0000005700000029000000160000002204030000002304080700" +
        "0000090000002204040000002324080B000000D200000022180100000022200300000021FF";
    const string Dead =
        "000B000B00200A00220807000000230814170000000E0000005700000000000000160000002204030000002304080700" +
        "0000090000002204040000002324080B000000D200000022180100000022200300000021FF";
    const string UnknownLevel =
        "000B000B00200A00220863000000230814170000000E0000005700000029000000160000002204030000002304080700" +
        "0000090000002204040000002324080B000000D200000022180100000022200300000021FF";
    const string ZeroDivisor =
        "000B000B00200A00220808000000230814170000000E0000005700000029000000160000002204030000002304080700" +
        "0000090000002204040000002324080B0000000000000022180100000022200300000021FF";
    const string NoMana33 =
        "000B000B00200A00220807000000230814170000000E0000005700000029000000160000002204030000002304080700" +
        "0000090000002204040000002324080B0000000000000022180200000022200300000021FF";
    const string NoMana42 =
        "000B000B00200A00220807000000230814170000000E0000005700000029000000160000002204030000002304080700" +
        "0000090000002204040000002324080B0000000000000022180100000022200A00000021FF";
    const string NearCaps =
        "000B000B00200A00220807000000230814170000000E00000057000000EB0000009400000022042E0000002304080700" +
        "000009000000220404000000232408D1000000D200000022180100000022200300000021FF";
    const string Full =
        "000B000B00200A00220807000000230814170000000E00000057000000ED0000009500000022042F0000002304080700" +
        "000009000000220404000000232408D2000000D200000022180100000022200300000021FF";
    const string Equipped =
        "000B000B00200A00220807000000230814170000000E0000005700000029000000160000002204030000002304080700" +
        "0000090000002204040000002324080B000000D200000022180100000022200300000021104A001300004101D2040000" +
        "0000000012070A001E000100000000000000000000000000000000000000000000000000000000000000000000000000" +
        "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000" +
        "00000000000000000000000000000000000000000000000000000000000000000000000011FF";
    const string Broken =
        "000B000B00200A00220807000000230814170000000E0000005700000029000000160000002204030000002304080700" +
        "0000090000002204040000002324080B000000D200000022180100000022200300000021104A001300004101D2040000" +
        "00000000120700001E000100000000000000000000000000000000000000000000000000000000000000000000000000" +
        "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000" +
        "00000000000000000000000000000000000000000000000000000000000000000000000011FF";

    static void Verify(string input, int previous, int second, string suffix, string[] packets,
        bool fighting = false, bool guarding = false, bool idle = false, int hpBonus = 0, int manaBonus = 0)
    {
        var result = NaturalRecovery.Apply(Convert.FromHexString(input), 0xBEEF, previous, second,
            Rules, fighting, guarding, idle, hpBonus, manaBonus);
        // The original codec replaces the final FF with the delta and a new FF.
        Check.Equal(input[..^2] + suffix, Convert.ToHexString(result.Save), "save");
        Check.Equal(packets.Length, result.Messages.Length, "packet count");
        for (int i = 0; i < packets.Length; i++)
            Check.Equal(packets[i], Convert.ToHexString(WorldNoticeCodec.Encode(result.Messages[i])), $"packet {i}");
    }

    [Test]
    static void RecoveryCoincidentTicks() =>
        Verify(Base, 14, 15, "200A00232008360000002200000022041200000022381500000021FF",
            [
                "71B6070036000000",
                "7185EFBE081600000000000000000000000000",
                "71B6080022000000",
                "7185EFBE091600000000000000000000000000",
                "71B6190015000000",
                "7185EFBE2A0A00000000000000000000000000",
                "71B60A0012000000"
            ]);

    [Test]
    static void RecoveryCatchUpWithBonuses() =>
        Verify(Base, 2, 11, "200A00232008500000004F00000022042100000022386500000021FF",
            [
                "71B6070050000000",
                "7185EFBE081E00000000000000000000000000",
                "71B608004F000000",
                "7185EFBE093500000000000000000000000000",
                "71B6190065000000",
                "7185EFBE2A3000000000000000000000000000",
                "71B60A0021000000"
            ], hpBonus: 29, manaBonus: 7);

    [Test]
    static void RecoveryOnlyPerSecond() =>
        Verify(Base, 3, 4, "200A0022681500000021FF",
            [
                "71B6190015000000",
                "7185EFBE2A0A00000000000000000000000000"
            ], fighting: true);

    [Test]
    static void RecoveryActiveFight() =>
        Verify(Base, 4, 6, "200A00222C0700000022381F00000021FF",
            [
                "71B619001F000000",
                "7185EFBE2A0E00000000000000000000000000",
                "71B60A0007000000"
            ], fighting: true);

    [Test]
    static void RecoveryIdleFight() =>
        Verify(Base, 4, 6, "200A00222C0C00000022381F00000021FF",
            [
                "71B619001F000000",
                "7185EFBE2A0E00000000000000000000000000",
                "71B60A000C000000"
            ], fighting: true, idle: true);

    [Test]
    static void RecoveryGuardOverridesIdleFight() =>
        Verify(Base, 4, 6, "200A00222C0900000022381F00000021FF",
            [
                "71B619001F000000",
                "7185EFBE2A0E00000000000000000000000000",
                "71B60A0009000000"
            ], fighting: true, guarding: true, idle: true);

    [Test]
    static void RecoveryNonpositiveManaGain() =>
        Verify(Base, 2, 3, "200A0022203600000022441500000021FF",
            [
                "71B6070036000000",
                "7185EFBE081600000000000000000000000000",
                "71B6190015000000",
                "7185EFBE2A0A00000000000000000000000000"
            ], manaBonus: -15);

    [Test]
    static void RecoveryExtendedHpCap() =>
        Verify(NearCaps, 14, 15, "200A00232008F30000009500000022042F0000002238D200000021FF",
            [
                "71B60700F3000000",
                "7185EFBE086400000000000000000000000000",
                "71B6080095000000",
                "7185EFBE096400000000000000000000000000",
                "71B61900D2000000",
                "7185EFBE2A6400000000000000000000000000",
                "71B60A002F000000"
            ], hpBonus: 6);

    [Test]
    static void RecoverySameSecond() =>
        Verify(Base, 15, 15, "FF", []);

    [Test]
    static void RecoveryDead() =>
        Verify(Dead, 14, 15, "FF", []);

    [Test]
    static void RecoveryUnknownLevel() =>
        Verify(UnknownLevel, 14, 15, "FF", []);

    [Test]
    static void RecoveryZeroDivisor() =>
        Verify(ZeroDivisor, 14, 15, "200A00232008360000002200000021FF",
            [
                "71B6070036000000",
                "7185EFBE081600000000000000000000000000",
                "71B6080022000000",
                "7185EFBE091600000000000000000000000000"
            ]);

    [Test]
    static void RecoveryNoMana33() =>
        Verify(NoMana33, 14, 15, "200A0022203600000022081200000021FF",
            [
                "71B6070036000000",
                "7185EFBE081600000000000000000000000000",
                "71B60A0012000000"
            ]);

    [Test]
    static void RecoveryNoMana42() =>
        Verify(NoMana42, 14, 15, "200A0022203600000022081200000021FF",
            [
                "71B6070036000000",
                "7185EFBE081600000000000000000000000000",
                "71B60A0012000000"
            ]);

    [Test]
    static void RecoveryNearCaps() =>
        Verify(NearCaps, 14, 15, "200A00232008ED0000009500000022042F0000002238D200000021FF",
            [
                "71B60700ED000000",
                "7185EFBE086400000000000000000000000000",
                "71B6080095000000",
                "7185EFBE096400000000000000000000000000",
                "71B61900D2000000",
                "7185EFBE2A6400000000000000000000000000",
                "71B60A002F000000"
            ]);

    [Test]
    static void RecoveryFull() =>
        Verify(Full, 14, 15, "FF", []);

    [Test]
    static void RecoveryEquipped() =>
        Verify(Equipped, 14, 15, "200A00232008380000002400000022041600000022381500000021FF",
            [
                "71B6070038000000",
                "7185EFBE080E00000000000000000000000000",
                "71B6080024000000",
                "7185EFBE090F00000000000000000000000000",
                "71B6190015000000",
                "7185EFBE2A0A00000000000000000000000000",
                "71B60A0016000000"
            ]);

    [Test]
    static void RecoveryBroken() =>
        Verify(Broken, 14, 15, "200A00232008360000002200000022041200000022381500000021FF",
            [
                "71B6070036000000",
                "7185EFBE081600000000000000000000000000",
                "71B6080022000000",
                "7185EFBE091600000000000000000000000000",
                "71B6190015000000",
                "7185EFBE2A0A00000000000000000000000000",
                "71B60A0012000000"
            ]);
}
