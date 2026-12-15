namespace Server;

static class ExpressionTests
{
    [Test] static void expression_visibility_lifetime_and_retries()
    {
        var path = Path.Combine(Path.GetTempPath(), Guid.NewGuid().ToString());
        try
        {
            using var w = new World(path, 3);
            foreach (int id in new[] { 1, 2 })
            {
                Check.Equal("OK", w.Execute($"create-basic {id} {id} {id * 4} 0"));
                Check.Equal("OK 1", w.Execute($"enter {id} {id} 0"));
            }
            var pose = new IdleExpression(9, [1,2,3,4,5]);
            var ctx = new ExpressionContext(1, new HashSet<int> { 9 });
            bool Apply(ExpressionDefinition d, long ms) => w.TrySelfExpression(1, 1, d, ctx, ms, 42);
            Check.True(!w.TrySelfExpression(1, 1, pose, new(1, new HashSet<int>()), 0));
            Check.True(!w.TrySelfExpression(1, 1, pose, ctx with { Health = 0 }, 0));
            Check.True(!w.TrySelfExpression(1, 1, pose, ctx with { Busy = true }, 0));
            Check.True(Apply(pose, 0));
            Check.Equal(1, w.VisibleExpressions(2, 1, 0).Length);
            Check.Equal("OK 1 7 0", w.Execute("move 2 1 0 1 7 0"));
            ExpressionSnapshot See(long at) => w.VisibleExpressions(2, 1, at).Single(x => x.Actor == 1);
            Check.Equal(5, See(0).Idle![4]);
            Check.True(Apply(new IdleExpression(0, [1,2,3,4,6]), 1));
            Check.True(See(1).Idle == null);
            var wave = new SocialExpression(0, 8, 2);
            Check.True(Apply(pose, 2) && Apply(wave, 2));
            Check.True(See(2).Idle == null && !Apply(pose, 81));
            Check.Equal(42u, See(81).Social!.Seed);
            Check.True(See(82).Social == null && Apply(wave, 82));
            Check.Equal("OK 1 5 0", w.Execute("move 1 1 0 1 5 0"));
            Check.True(See(83).Social == null && Apply(wave, 83));
            Check.Equal("OK 1 5 0", w.Execute("move 1 1 0 1 5 0"));
            Check.True(See(84).Social != null);
            Check.Equal("OK 2", w.Execute("enter 1 1 1"));
            Check.True(See(85).Social == null);
        }
        finally { File.Delete(path); }
    }
}
