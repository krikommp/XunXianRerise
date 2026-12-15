using System.Security.Cryptography;
namespace Server;

internal static class FuryArchiveFixture
{
    // Historical server-mb-current.dpk, frozen against game-tables.tsv.
    private static readonly (int Block,string Name,string Hash)[] Entries = [
        (553,"etc/level_st.txt","4351b92a357f307d86459af07edf4d194dff2957a688f15d3dfe633af4cd8a7e"),
        (2184,"index_list.txt","27a0b251a55028f640648d983ebc2aca0bac20b00bd6970e1e5de524496c7d66"),
        (2287,"item/item_list.txt","2c62b719fa4b8b9120f07b6ba0e038cdfc7f59e85b27d1235d44c155d4bead7a"),
        (2539,"item/item_list2.txt","0bc80d32cf631b0498ac4d4e6e7c582e5a1bc7084de3d39fd3717ba26043c891"),
        (2776,"item/item_list3.txt","41ea56f0f3fc8e81b56f6b5e1a0cf84d68ebcdd1101c2a53c1157360bf76b6b1"),
        (4250,"object/init_profession.txt","6f0c7e5d66399febdac603175320c2b4b968b9ee6b2e0d790efe36dffc78e676"),
        (8540,"skill/method_data_ls.txt","bce047e8e64eafc8bb1ff536e522cae64f7a37a96523766c4e1ce47b9724ee74"),
        (8967,"skill/skill_data_ls.txt","7d6570a0872b80af95eb673fad22b86829b112cfede3d7454ccea4a9b7640329"),
        (9206,"skill/state_data.txt","27d207ea40a1f5e915efa8ac5db4dd9090f37de1ceb4825fe3c9db527f91e4d6"),
        (9337,"skill/state_group.txt","1a6ff169e32394cb888bb68fa42ace7f958b65a379d8497312fb59db23d2b73d"),
        (9707,"skill/trigger_ls.txt","1666a9f4a1e96f26e494c9fd35171a99d59d3e22ea7f11b13975b10c710029fe")
    ];
    internal static void Verify(string file)
    {
        var catalog=ResourceCatalog.Read(file);
        foreach (var (block,name,expected) in Entries)
        {
            var bytes=DpkPackage.Read(file,block);
            Check.Equal(expected,Convert.ToHexStringLower(SHA256.HashData(bytes)),name);
            Check.True(catalog.ReadMember(name).SequenceEqual(bytes));
        }
    }
}
