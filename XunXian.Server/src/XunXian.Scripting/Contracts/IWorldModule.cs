namespace XunXian.Scripting.Modules;

public enum ModuleDomain { Skill, Buff, Monster, Npc, Quest, Instance, Event }
public sealed record ModuleDependency(string Id, Version Version);
public sealed record WorldModuleManifest(string Id, Version Version, ModuleDomain Domain, int ContractVersion = 1,
    ModuleDependency[]? Dependencies = null, int StateSchema = 1);
public sealed record ModuleInvocation(long InstanceId, ushort Scene, IReadOnlyDictionary<string, long> State, byte? Line = null);
public sealed record ModuleTick(bool Finished, int? NoticeId = null);

public interface IWorldModule : IDisposable
{
    WorldModuleManifest Manifest { get; }
    void Validate();
    IModuleExecution Start(ModuleInvocation invocation);
}

public interface IModuleExecution : IDisposable
{
    ModuleTick Advance(long worldFrame);
}
