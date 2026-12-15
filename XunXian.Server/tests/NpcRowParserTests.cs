namespace Server;

static class NpcRowParserTests
{
    private const string Xml = "<Root><Mark><Nodes><value><Pos>{1,2,3}</Pos></value><value><Pos>{NaN,0,1}</Pos></value><value><Pos>{7,8,9}</Pos></value></Nodes></Mark></Root>";

    [Test] static void invalid_coordinates_preserve_xml_ordinals()
    {
        var markers = new RefreshMarkers(Xml);
        var fields = new string[41];
        Array.Fill(fields, "");
        fields[2] = "3*4";
        fields[6] = "3";
        fields[39] = "1";
        int resolved = 0;
        var parsed = NpcRowParser.Parse(5, fields, markers, (point, literal) =>
        {
            Check.True(literal);
            resolved++;
            return point.X == 7 ? null : new(1, new(point.X, point.Z));
        });
        Check.Equal(2, resolved);
        var picks = FirstNpcDispatch.Plan(1,[parsed.Row!],[0,1,0],[]);
        Check.True(picks[0].Marker == null && picks[2].Marker == null);
        Check.Equal(new NpcFreePosition(1,3),picks[1].Marker!.Portal);
        Check.Equal(4,picks[1].Template);
        var scene = new SceneRefreshObjects();
        var defs = new NpcDefinitions(ResourceCatalog.Read(Check.ResourceRoot));
        var nav = new NpcFreeNavigation(new(1,0,0,8,1,[]),3,(x,z)=>0);
        var outcomes = FirstNpcDispatch.Run(scene,defs,nav,1,[parsed.Row!],[0,1,0],[]);
        Check.True(outcomes.All(x=>x.State == "navigation_unresolved"));
        Check.Equal(0,scene.Query(1).Length);
    }

    [Test] static void unresolved_refresh_fields_never_bind_markers()
    {
        var markers = new RefreshMarkers(Xml);
        var fields = Enumerable.Repeat("",41).ToArray();
        fields[6] = "1";
        string Status() => NpcRowParser.Parse(1,fields,markers,(_,_)=>throw new Exception("unexpected resolution")).Status;
        fields[12] = "weather";
        Check.Equal("time_or_weather_branch",Status());
        fields[12] = "";
        fields[40] = "1";
        Check.Equal("calendar_seeded_candidates",Status());
        fields[40] = "";
        fields[9] = "2.5";
        Check.Equal("direction_resolution_required",Status());
        fields[9] = "";
        fields[2] = "12*?";
        Check.Equal("unverified_candidate_vector",Status());
        fields[7] = "missing";
        Check.Equal("no_matching_markers",Status());
    }
}
