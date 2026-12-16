using System.Globalization;
namespace Server;

// Trusted offline stdin/stdout driver. Each process owns one scene instance.
internal sealed class SceneWorker(SavedScene scene, SceneRules rules, SceneCommands? commands)
{
    private readonly Dictionary<ulong,SceneMember> members = [];
    private static ulong Id(string s) => ulong.Parse(s, CultureInfo.InvariantCulture);
    private static float Coordinate(string s) => float.Parse(s, NumberStyles.Float, CultureInfo.InvariantCulture);

    public static int Run(string[] args)
    {
        if (args.Length is not (7 or 8)) throw new ArgumentException("scene <directory> <sceneId> <host> <instance> <radius> <resourceRoot> [mapDirectory]");
        var template = new SceneTemplate(ushort.Parse(args[2]),byte.Parse(args[3]),ushort.Parse(args[5]));
        var resources = new SceneRules(args[6]);
        if (args.Length == 8)
        {
            var map = resources.Catalog.Lookup(123,template.SceneId,0);
            string actual = new DirectoryInfo(args[7]).Name;
            if (map.Status != "ok" || map.Text != actual)
                throw new InvalidDataException("scene_map_mismatch");
        }
        using var instance = new SavedScene(args[1],template,uint.Parse(args[4]));
        var commands = args.Length == 8 ? new SceneCommands(instance,resources,args[7]) : null;
        var worker = new SceneWorker(instance,resources,commands);
        Console.WriteLine("READY scene");
        while (Console.ReadLine() is string line)
        {
            try { Console.WriteLine(worker.Dispatch(line.Split(' ',StringSplitOptions.RemoveEmptyEntries))); }
            catch (Exception e) when (e is ArgumentException or FormatException or OverflowException or InvalidDataException)
            { Console.WriteLine("ERR malformed"); }
            catch (InvalidOperationException e) { Console.WriteLine("ERR " + e.Message); }
            catch (IOException) { Console.WriteLine("ERR world_io"); }
        }
        return 0;
    }

    private string Dispatch(string[] words)
    {
        if (words is ["npc-defeat" or "npc-loot" or "npc-drop-cleared" or "npc-death" or "npc-tick" or "refresh-area" or "refresh-npcs" or "refresh-still" or "door",..])
            return commands?.Run(words) ?? "ERR navigation_disabled";
        if (words is ["import",var blob])
        {
            scene.Import(Convert.FromBase64String(blob));
            return "OK";
        }
        if (words is ["enter",var character,var account])
        {
            var entered = scene.Enter(Id(character),Id(account));
            members[entered.Id] = entered;
            return $"OK {entered.Generation} {scene.Revision(entered)}";
        }
        if (words.Length < 3) return "ERR malformed";
        if (!members.TryGetValue(Id(words[1]),out var member) || member.Generation != Id(words[2])) return "ERR world:StaleSession";
        switch (words)
        {
            case ["series-cast",_,_,var versionCast,var opCast,var skillCast,var castTarget,var castTime]:
                return commands?.CastSeries(member,Id(versionCast),Id(opCast),int.Parse(skillCast),ushort.Parse(castTarget),castTime,rules) ?? "ERR navigation_disabled";
            case ["series-start",_,_,var seriesId,var primary,var startTime]:
                return commands?.BeginSeries(member,int.Parse(seriesId),ushort.Parse(primary),startTime) ?? "ERR navigation_disabled";
            case ["series-poll",_,_,var pollTime,var visible]:
                return commands?.PollSeries(member,pollTime,visible,rules) ?? "ERR navigation_disabled";
            case ["npc-strike",_,_,var npc,"physical" or "spell",var flat,var percent,var luck,var scaling,var instant]:
                return commands?.Impact(member,ushort.Parse(npc),0,instant,rules,new Strike(words[4]=="spell",uint.Parse(flat),
                    ushort.Parse(percent),ushort.Parse(luck),ushort.Parse(scaling))) ?? "ERR navigation_disabled";
            case ["npc-hit",_,_,var victim,var damage,var at]:
                return commands?.Impact(member,ushort.Parse(victim),int.Parse(damage),at,rules) ?? "ERR navigation_disabled";
            case ["collect",_,_,var revLoot,var opLoot,var corpse,var time,var unix,var capacity]:
                return commands?.Collect(member,Id(revLoot),Id(opLoot),ushort.Parse(corpse),time,long.Parse(unix),int.Parse(capacity)) ?? "ERR navigation_disabled";
            case ["leave",_,_]:
                commands?.Release(member);
                scene.Leave(member);
                members.Remove(member.Id);
                return "OK";
            case ["preview",_,_]: return "OK " + Convert.ToBase64String(CharacterPreview.Encode(scene.Snapshot(member)));
            case ["gear-stats",_,_]:
                var bonuses = EquipmentRuntime.FlatEquipmentAttributes(rules.Row,scene.Snapshot(member));
                return "OK " + string.Join(' ',bonuses.OrderBy(p => p.Key).Select(p => $"{p.Key}={p.Value}"));
            case ["snapshot",_,_]: return "OK " + Convert.ToBase64String(scene.Snapshot(member));
            case ["appearance",_,_,var target]:
                if (!members.TryGetValue(Id(target),out var subject)) return "ERR world:NotVisible";
                return "OK " + string.Join(' ',scene.VisibleEquipment(member,subject,rules.Row));
            case ["nearby",_,_]: return "OK " + string.Join(' ',scene.Nearby(member));
            case ["move",_,_,var revision,var operation,var x,var y,var z]:
                return scene.Move(member,Id(revision),Id(operation),Coordinate(x),Coordinate(y),Coordinate(z));
            case ["recover",_,_,var rev,var op,var actor,var before,var after]:
                var receipt = scene.Recover(member,Id(rev),Id(op),ushort.Parse(actor),int.Parse(before),int.Parse(after),rules.Recovery);
                return receipt.Result.StartsWith("OK ",StringComparison.Ordinal) ? $"{receipt.Result} {receipt.Messages.Length}" : receipt.Result;
            case ["revive",_,_,var version,var request]:
                return scene.ReviveAtPortal(member,Id(version),Id(request),rules.Portal);
            default: return SceneGameplay.Dispatch(scene, rules, member, words);
        }
    }
}
