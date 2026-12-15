using System.Text;

namespace Server;

static class SiteListTests
{
    const string Fixture = "00000a pos[-1,12]\r\n00f STAIRS\r\n-1 10\n";

    [Test]
    static void DecodesPythonSiteListFixture()
    {
        var result = SiteList.Decode(Encoding.ASCII.GetBytes(Fixture));
        Check.Equal<int?>(10, result.Trailer);
        Check.True(result.Sites is [{ Id: "00000a", Xz: [-1, 12], Name: null },
            { Id: "00f", Name: "STAIRS", Xz: null }]);
        Check.True(result.LinesRaw is ["00000a pos[-1,12]", "00f STAIRS", "-1 10"]);
    }

    [Test]
    static void PreservesRepeatedIdsAndDoorPrefixesInOrder()
    {
        var result = SiteList.Decode("Af  NORTH gate \rAf pos[0,-2]\nAf \t\n-1 00"u8.ToArray());
        Check.Equal<int?>(0, result.Trailer);
        Check.True(result.Sites is [{ Name: " NORTH gate " }, { Xz: [0, -2] }, { Name: "\t" }]);
        Check.True(result.DoorPrefixes["Af"] is ["NORTH", "pos[0,-2]"]);
    }

    [Test]
    static void RejectsMalformedSiteLists()
    {
        foreach (string bad in new[] { Fixture + "aa extra\n", "a pos[1,]\n-1 0", "0 place\n",
            "g name\n-1 0", "a \n-1 0", "a\tname\n-1 0", "a pos[+1,2]\n-1 1", "-1 -1",
            "-1 2147483648", "-1 0\n\n", "-1 0\n-1 1", "a \xff\n-1 0" })
        {
            try { SiteList.Decode(Encoding.Latin1.GetBytes(bad)); }
            catch (InvalidDataException) { continue; }
            throw new Exception($"Accepted invalid sitelist {bad}");
        }
    }
}
