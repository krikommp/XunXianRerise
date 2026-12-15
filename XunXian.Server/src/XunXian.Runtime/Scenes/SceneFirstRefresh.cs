namespace Server;

public sealed record AreaSpawnReport(string Status, SpawnResult[] Npcs, StillSpawn[] Stills);

public sealed partial class SavedScene
{
    public AreaSpawnReport FirstRefresh(ResourceCatalog catalog, RefreshMarkers markers, int area, long seed)
    {
        ObjectDisposedException.ThrowIf(disposed,this);
        var nav=navigation ?? throw new InvalidOperationException("navigation not attached");
        if (AreaError(catalog,area) is string error) return new(error,[],[]);
        var random=new RefreshRandom(seed);
        NpcRefreshRow[] Rows(bool still)
        {
            var batch=AreaRefreshTable.ReadAll(catalog,area,markers,nav.Resolver.Resolve,true,still);
            if (batch.Status!="ok") throw new InvalidDataException(batch.Status);
            return batch.Entries.Select(e=>e.Result.Row).OfType<NpcRefreshRow>().ToArray();
        }
        var npcRows=Rows(false);
        var stillRows=Rows(true);
        var npc=random.ForRows(npcRows);
        var still=random.ForRows(stillRows);
        var created=FirstNpcDispatch.Run(Refresh,new NpcDefinitions(catalog),nav.Navigation,area,npcRows,
            npc.Candidates,npc.Markers,npc.Directions);
        var plan=FirstNpcDispatch.Plan(area,stillRows,still.Candidates,still.Markers,still.Directions,nav.Navigation);
        return new("ok",created,plan.Select(p=>Refresh.InitializeStill(p,catalog,doors)).ToArray());
    }
}
