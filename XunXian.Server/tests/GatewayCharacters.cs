using XunXian.Runtime.ControlPlane;
using XunXian.Persistence;
using XunXian.Gateway.Handlers;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;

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

    internal static void Learn(OfflineControlPlane plane, ulong id, int skill)
    {
        var key = id.ToString();
        plane.WriteSave(key, SavedSkills.GrantPlayerSkills(plane.ReadSave(key)!, [skill]).Blob);
    }

    [Test]
    static void original_character_list_includes_owned_previews_and_preserves_selection()
    {
        var plane = new OfflineControlPlane(null);
        Seed(plane, "roster", 42);
        Seed(plane, "roster", 43);
        Seed(plane, "other", 44);
        var handlers = new GatewayPacketHandlers(plane);
        using var game = handlers.Game;
        var peer = new GatewayPeerSession(1) { OriginalClient = true };
        void Send(byte[] body) => handlers.DispatchChannel(peer, 0,
            NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteGms, body), [peer]);
        Send(NativeAppCodecs.EncodeGmsLoginReq("roster", "pw"));
        var replies = handlers.DispatchChannel(peer, 0,
            NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsCharInfoReq()), [peer]);
        var previews = replies.Select(reply => reply.Message).OfType<GmsCharacterPreview>().ToArray();
        Check.Equal(2, previews.Length);
        Check.True(previews.Select(preview => preview.CharacterId).SequenceEqual(new ulong[] { 42, 43 }));
        Check.True(previews.All(preview => preview.OriginalClient));
        Check.Equal(42UL, ((GmsCharInfoReply)replies[^1].Message).CharacterId);
        Check.Equal(42UL, peer.CharacterId);
        Send(NativeAppCodecs.EncodeGmsSelectCharReq(43));
        Check.Equal(43UL, peer.CharacterId);
        Check.Equal(43UL, peer.SelectedCharacterId!.Value);
        Send(NativeAppCodecs.EncodeGmsSelectCharReq(44));
        Check.Equal(43UL, peer.CharacterId);
        var refreshed = handlers.DispatchChannel(peer, 0,
            NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsCharInfoReq()), [peer]);
        Check.Equal(2, refreshed.Count(reply => reply.Message is GmsCharacterPreview));
        Check.Equal(43UL, ((GmsCharInfoReply)refreshed[^1].Message).CharacterId);
        Check.Equal(43UL, peer.CharacterId);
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

sealed class GatewaySkillFixture(int selfCooldown = 0) : IOnlineSkillRules
{
    public CastProgram Compile(int id, int rank, IReadOnlySet<int> states, bool targetDown, Func<int, int> draw, bool npc = false) =>
        id switch
        {
            2045 => new(2045, 2, 0, 15, false, .2, [new CastSpend(.1, 8, 30), new CastContact(.2, 15, 120, 0)]),
            4001 => new(4001, 0, 0, 20, false, 0, [new CastSpend(0, 8, 13), new CastContact(0, 20, 25, 0)]),
            4002 => new(4002, 0, 0, 5, true, 0, [new CastSpend(0, 8, 13), new CastContact(0, 5, 25, 0)]),
            4028 => new(4028, selfCooldown, 0, 0, false, 0, [new CastSpend(0, 8, 10), new CastState(0, 6002, 60, 0, 0)]),
            _ => throw new InvalidDataException()
        };
    public float ActorRadius(int template) => 0;
    public float GroundSpeed(int template, int column) => .2f;
    public bool HasWeapons(byte[] save, int flags) => flags == 0;
    public int NpcPhysicalDamage(int power, int level, CastContact hit, byte[] target) => (int)hit.Flat;
    public int PhysicalDamage(byte[] source, CastContact hit, int? template, byte[]? target, IEnumerable<ushort> activeGroups) => (int)hit.Flat;
    public RecoveryRules Recovery => throw new NotSupportedException();
}
