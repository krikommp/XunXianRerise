namespace Server;

static class FurySkillTests
{
    [Test] static void fury_resolves_trigger_state_and_timing()
    {
        var group = new string[22];
        group[2]="20091*20092*20095"; group[20]="7"; group[21]="50";
        var root = Environment.GetEnvironmentVariable("XX_FURY_ROOT");
        var catalog = root == null ? null : new FuryTables(ResourceCatalog.Read(root));
        var rows = new Dictionary<(int,int),string[]>();
        void Add(int table,int key,params (int Index,string Value)[] values)
        {
            var row = new string[21];
            foreach(var (index,value) in values) row[index]=value;
            rows[(table,key)]=row;
        }
        Add(191,20091,(2,"200182*200187"),(6,"6"),(19,"11001"),(20,"100"));
        Add(191,20092,(6,"35")); Add(191,20095,(6,"5"));
        Add(192,200182,(2,"20010"),(3,"5"),(4,"1"),(5,"20"),(6,"1"));
        Add(192,200187,(1,"4"),(2,"10001"),(3,"0"),(4,"3"));
        Add(205,11001,(3,"11001")); Add(204,11001,(2,"10"),(10,"1"),(15,"2"));
        IReadOnlyList<string>? Lookup(int table,int key) => table==190 && key==2035 ? group : catalog==null ? rows[(table,key)] :
            catalog.Row(table,key);
        Check.Equal(new FurySkill(7,50,0.2,0.24,11001,20,1,2,10,1.84),FurySkill.Load(Lookup));
        if (catalog != null) Check.True(catalog.Skipped.Contains(("skill/state_group.txt",6644)));
        foreach(var invalid in new[]{"200182*200182*200187","200182"})
        {
            rows[(191,20091)][2]=invalid;
            try { FurySkill.Load((t,k)=>t==190?group:rows[(t,k)]); throw new Exception("bad trigger accepted"); }
            catch(InvalidDataException) { }
        }
    }
}
