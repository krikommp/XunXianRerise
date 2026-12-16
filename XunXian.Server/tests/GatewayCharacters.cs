using XunXian.Runtime.ControlPlane;
using XunXian.Persistence;

namespace Server;

static class GatewayCharacters
{
    internal static void Seed(OfflineControlPlane plane, string account, ulong id, float x = 0, float z = 0)
    {
        plane.WriteSave(id.ToString(), SavedPlayerState.UpdateAttributes(SaveWriter.EncodePlayerSave(id, OfflineCharacters.AccountId(account),
            account, sceneId: 1, gzsIndex: 1, positionXyz: [x, 0, z]), new Dictionary<int, int>
            {
                [PlayerAttributeIds.Model] = 4, [PlayerAttributeIds.Level] = 1, [PlayerAttributeIds.Career] = 3,
                [PlayerAttributeIds.Health] = 1000, [PlayerAttributeIds.Mana] = 500, [10] = 100
            }));
    }

    [Test]
    static void offline_character_requires_matching_owner_and_key()
    {
        var plane = new OfflineControlPlane(null);
        Seed(plane, "one", 42);
        var characters = new OfflineCharacters(plane);
        Check.Equal(42UL, characters.Resolve(OfflineCharacters.AccountId("one")));
        Check.True(characters.Resolve(OfflineCharacters.AccountId("two")) != 42);
        Check.True(characters.Read(OfflineCharacters.AccountId("two"), 42) == null);
        plane.WriteSave("43", plane.ReadSave("42")!);
        Check.True(characters.Read(OfflineCharacters.AccountId("one"), 43) == null);
    }
}
