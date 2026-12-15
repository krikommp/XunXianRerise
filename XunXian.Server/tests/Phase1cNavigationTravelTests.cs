using System.Text;
using System.Xml.Linq;
using XunXian.Resources.Mount;
using XunXian.Resources.Navigation;
using XunXian.Resources.Travel;
using XunXian.Resources.World;

namespace Server;

static class Phase1cNavigationTravelTests
{
    [Test]
    static void mark_region_queries_parse_and_select_overlapping_polygons()
    {
        var xml = XDocument.Parse("""
            <Root>
              <Mark>
                <Regions>
                  <value>
                    <Type>SCN</Type>
                    <Alias>outer</Alias>
                    <Param>100*50</Param>
                    <Points>
                      <value><Pos>0,0,0</Pos><Type>1</Type></value>
                      <value><Pos>100,0,0</Pos><Type>1</Type></value>
                      <value><Pos>100,0,100</Pos><Type>1</Type></value>
                      <value><Pos>0,0,100</Pos><Type>1</Type></value>
                    </Points>
                  </value>
                  <value>
                    <Type>SCN</Type>
                    <Alias>inner</Alias>
                    <Param>101*80</Param>
                    <Points>
                      <value><Pos>20,0,20</Pos><Type>1</Type></value>
                      <value><Pos>60,0,20</Pos><Type>1</Type></value>
                      <value><Pos>60,0,60</Pos><Type>1</Type></value>
                      <value><Pos>20,0,60</Pos><Type>1</Type></value>
                    </Points>
                  </value>
                </Regions>
              </Mark>
            </Root>
            """).Root!;

        var regions = MarkRegionQueries.ParseMarkRegions(xml);
        Check.Equal(2, regions.Length);
        Check.Equal("polygon_candidate", regions[0].Shape);
        Check.Equal(100, regions[0].AreaId);

        var hit = MarkRegionQueries.QueryMarkRegion(regions, 30f, 100f, 30f, 0);
        Check.Equal("matched", hit.State);
        Check.Equal(101, hit.Winner!.AreaId);
        Check.Equal("selected_by_height_parameter", hit.Winner.Decision);
    }

    [Test]
    static void scene_catalog_loads_scene_components_and_travel_index()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase1c-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            var scn = Directory.CreateDirectory(Path.Combine(dir.FullName, "resource", "scn", "fb_test", "area"));
            var enc = System.Text.CodePagesEncodingProvider.Instance.GetEncoding(54936)!;

            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"), enc.GetBytes(
                "hdr\n" +
                "area\t121\tareas\t1\t1\t0\t3*0*3*0*0*0*0*0*0*0*0*0*0*0*0*0*4\n" +
                "scene\t123\tscenes\t1\t1\t0\t3*0*4*0\n" +
                "path\t125\tpaths\t1\t1\t0\t3*0*0*0*0*0*0*0*0*0\n" +
                "link\t130\tlinks\t0\t1\t0\t0*0*0*4*0*4\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "areas.txt"), enc.GetBytes(
                "h\nA\t10\ta1" + new string('\t', 14) + "1\nB\t20\ta2" + new string('\t', 14) + "1\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "scenes.txt"), enc.GetBytes(
                "h\nfb_test\t1\t10*20\t33\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "paths.txt"), enc.GetBytes(
                "h\np1\t200\t0\t0\t0\t0\t0\t0\t10\t20\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "links.txt"), enc.GetBytes(
                "h\n300\t10\t20\t200\t50\t10*20\n"));

            File.WriteAllBytes(Path.Combine(scn.Parent!.FullName, "mark.xml"),
                Encoding.UTF8.GetBytes("<Root><Mark><Regions /></Mark></Root>"));
            // Valid TerrainHeight (version=100, 16x16 empty tiles)
            using (var ms = new MemoryStream())
            using (var bw = new BinaryWriter(ms))
            {
                bw.Write((uint)100);
                for (int tx = 0; tx < 16; tx++)
                for (int tz = 0; tz < 16; tz++)
                {
                    bw.Write(tx);
                    bw.Write(tz);
                    bw.Write(0);
                }
                File.WriteAllBytes(Path.Combine(scn.FullName, "height.float"), ms.ToArray());
            }

            using var resources = new WorldResources(dir.FullName, ["mb", "scn"]);
            var catalog = new SceneCatalog(resources);
            Check.Equal(1, catalog.PreloadCandidates().Length);
            Check.Equal("available", catalog.ComponentStatus(1, "mark"));
            Check.Equal("missing_component", catalog.ComponentStatus(1, "drt"));

            var loaded = catalog.Load(1);
            Check.Equal("fb_test", loaded.Entry.Directory);
            Check.True(loaded.Terrain != null);

            var main = TableSet.Load(resources, "mb");
            var travel = TravelResourceIndex.Build(main);
            Check.Equal("ok", travel.Status);
            Check.Equal(1, travel.Paths.Length);
            Check.Equal(1, travel.Links.Length);
            Check.True(travel.Links[0].SequenceEndpointsMatch);
            Check.True(travel.Links[0].SequenceLengthMatches);
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }
}
