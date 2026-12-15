namespace Server;

static class RefreshRandomTests
{
    [Test] static void python_integer_seed_and_rejection_sampling()
    {
        Check.Equal(1654615998,new RefreshRandom(0).Draw());
        Check.Equal(478163327,new RefreshRandom(-42).Draw());
        Check.Equal(445128065,new RefreshRandom(1L<<40).Draw());
        Check.Equal(1691753470,new RefreshRandom(long.MinValue).Draw());
        var r=new RefreshRandom(42);
        for (int i=1;i<1000;i++) _=r.Draw();
        Check.Equal(1952996248,r.Draw());
    }

    [Test] static void draws_interleave_across_attempts_and_kinds()
    {
        var r=new RefreshRandom(42);
        var npc=r.ForRows([new(1,2,true,[1],[null],1)]);
        Check.True(npc.Candidates.SequenceEqual([478163327,1051802512]));
        Check.True(npc.Markers.SequenceEqual([107420369,958682846]));
        Check.True(npc.Directions.SequenceEqual([1181241943,599310825]));
        var still=r.ForRows([new(2,1,true,[],[]),new(3,1,false,[2],[null])]);
        Check.True(still.Candidates.SequenceEqual([440213415]));
        Check.Equal(0,still.Markers.Length);
    }
}
