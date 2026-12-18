using System.Security;
using XunXian.Protocol;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;
using XunXian.Scripting.Modules;

namespace Server;

static class WorldModuleTests
{
    static string Project(DirectoryInfo directory)
    {
        string script = SecurityElement.Escape(typeof(IWorldModule).Assembly.Location)!;
        string gameplay = SecurityElement.Escape(typeof(IOnlineSkillRules).Assembly.Location)!;
        string project = Path.Combine(directory.FullName, "FixtureModule.csproj");
        File.WriteAllText(project, $"""
            <Project Sdk="Microsoft.NET.Sdk">
                <PropertyGroup><TargetFramework>net10.0</TargetFramework><ImplicitUsings>enable</ImplicitUsings></PropertyGroup>
                <ItemGroup>
                    <Reference Include="XunXian.Scripting"><HintPath>{script}</HintPath><Private>false</Private></Reference>
                    <Reference Include="XunXian.Gameplay"><HintPath>{gameplay}</HintPath><Private>false</Private></Reference>
                </ItemGroup>
            </Project>
            """);
        return project;
    }

    static async Task<WorldModuleManifest> Build(WorldModules modules, string project)
    {
        var result = await ModuleDevelopment.BuildAsync(modules, project);
        Check.True(result.Succeeded, result.Output);
        return result.Manifest!;
    }

    [Test]
    static async Task module_compiler_failure_rollback_and_live_instance_coexistence()
    {
        var root = Directory.CreateTempSubdirectory("xx-module-test-");
        try
        {
            var project = Project(root);
            var source = Path.Combine(root.FullName, "Module.cs");
            void Write(int revision) => File.WriteAllText(source, $$"""
                using XunXian.Scripting.Modules;
                public sealed class Fixture : IWorldModule
                {
                    public WorldModuleManifest Manifest => new("fixture.instances", new Version({{revision}}, 0), ModuleDomain.Instance);
                    public void Validate() { }
                    public IModuleExecution Start(ModuleInvocation request) => new Run();
                    public void Dispose() { }
                    private sealed class Run : IModuleExecution
                    {
                        public ModuleTick Advance(long frame) => new(false, {{8000 + revision}});
                        public void Dispose() { }
                    }
                }
                """);
            var saves = new OfflineControlPlane();
            GatewayCharacters.Seed(saves, "modules", 402);
            using var game = new OnlineGame(saves);
            var player = new OnlinePlayer { AccountId = OfflineCharacters.AccountId("modules"), CharacterId = 402 };
            Check.True(game.Enter(player, saves.ReadSave("402")!, 60) != null);
            Write(1);
            var v1 = await Build(game.Modules, project);
            Check.True(game.Modules.Acquire(v1.Id) == null);
            game.Step(10, 60);
            Check.True(game.ModuleRuns.Start(v1.Id, new(1, 1, new Dictionary<string, long>())));
            Write(2);
            var v2 = await Build(game.Modules, project);
            game.Step(11, 60);
            Check.Equal(v1.Id, v2.Id);
            Check.True(game.ModuleRuns.Start(v2.Id, new(2, 1, new Dictionary<string, long>())));
            var messages = game.Step(12, 60).Select(d => d.Message).OfType<SceneText>().Select(m => m.TalkId).ToArray();
            Check.True(messages.SequenceEqual([8001, 8002]));

            File.WriteAllText(source, "this fails compilation");
            Check.True(!(await ModuleDevelopment.BuildAsync(game.Modules, project)).Succeeded);
            using (var active = game.Modules.Acquire(v1.Id)) Check.Equal(v2.Version, active!.Manifest.Version);
            Check.True(game.ModuleRuns.Stop(v1.Id, 1));
            var oldContext = game.Modules.ReleasedContext(v1.Id, v1.Version);
            Check.True(oldContext != null);
            for (int attempt = 0; attempt < 20 && oldContext!.IsAlive; attempt++)
            {
                GC.Collect();
                GC.WaitForPendingFinalizers();
                GC.Collect();
            }
            Check.True(!oldContext!.IsAlive);
            var audit = new List<ModuleAudit>();
            var admin = new ModuleAdministration(game.Modules, (actor, _) => actor == "operator", audit.Add);
            try { admin.Rollback("viewer", v1.Id, v1.Version); throw new Exception("missing authorization"); }
            catch (UnauthorizedAccessException) { }
            var manifest = Path.Combine(root.FullName, "release.json");
            File.WriteAllText(manifest, $$"""{"id":"{{v1.Id}}","version":"{{v1.Version}}"}""");
            var local = new ModuleAdministration(game.Modules, (actor, _) => actor == ModuleReleaseFile.Actor, audit.Add);
            var release = new ModuleReleaseFile(manifest, local);
            release.Check();
            release.Check();
            game.Step(13, 60);
            Check.True(game.ModuleRuns.Start(v1.Id, new(3, 1, new Dictionary<string, long>())));
            messages = game.Step(14, 60).Select(d => d.Message).OfType<SceneText>().Select(m => m.TalkId).ToArray();
            Check.True(messages.SequenceEqual([8002, 8001]));
            Check.True(audit.Select(entry => entry.Accepted).SequenceEqual([false, true]));
        }
        finally { root.Delete(true); }
    }

    [Test]
    static async Task skill_v2_requires_typed_non_null_skills_before_publication()
    {
        var root = Directory.CreateTempSubdirectory("xx-skill-v2-module-test-");
        try
        {
            using var modules = new WorldModules();
            var project = Project(root);
            void Write(string contract, string skillMembers) => File.WriteAllText(Path.Combine(root.FullName, "Module.cs"), $$"""
                using System.Collections.Immutable;
                using XunXian.Gameplay.Skills;
                using XunXian.Scripting.Modules;
                public sealed class Fixture : {{contract}}
                {
                    public WorldModuleManifest Manifest => new("fixture.skills-v2", new Version(1, 0), ModuleDomain.Skill, 2);
                    public void Validate() { }
                    public IModuleExecution Start(ModuleInvocation request) => throw new NotSupportedException();
                    public void Dispose() { }
                    {{skillMembers}}
                }
                """);
            Write("IWorldModule", "");
            var missingContract = await ModuleDevelopment.BuildAsync(modules, project);
            Check.True(!missingContract.Succeeded);
            Check.True(missingContract.Output.Contains("requires ISkillModuleV2", StringComparison.Ordinal));

            string Members(string skills) => $"""
                public ImmutableDictionary<SkillKey, CompiledSkill> Skills => {skills};
                public ISkillBehavior GetBehavior(SkillKey key) => null;
                """;
            Write("ISkillModuleV2", Members("null"));
            var missingSkills = await ModuleDevelopment.BuildAsync(modules, project);
            Check.True(!missingSkills.Succeeded);
            Check.True(missingSkills.Output.Contains("ISkillModuleV2.Skills must not be null", StringComparison.Ordinal));

            Write("ISkillModuleV2", Members("ImmutableDictionary<SkillKey, CompiledSkill>.Empty"));
            var manifest = await Build(modules, project);
            Check.True(modules.Publish().Applied);
            using var lease = modules.Acquire(manifest.Id);
            Check.True(lease?.Module is ISkillModuleV2 { Skills.IsEmpty: true });
        }
        finally { root.Delete(true); }
    }

    [Test]
    static async Task skill_projectile_keeps_module_version_until_impact()
    {
        var root = Directory.CreateTempSubdirectory("xx-skill-module-test-");
        try
        {
            var project = Project(root);
            void Write(int revision) => File.WriteAllText(Path.Combine(root.FullName, "Module.cs"), $$"""
                using Server;
                using XunXian.Scripting.Modules;
                public sealed class Fixture : IWorldModule, IOnlineSkillRules
                {
                    public WorldModuleManifest Manifest => new("fixture.skills", new Version({{revision}}, 0), ModuleDomain.Skill);
                    public void Validate() { }
                    public IModuleExecution Start(ModuleInvocation request) => throw new NotSupportedException();
                    public void Dispose() { }
                    public CastProgram Compile(int id, int rank, IReadOnlySet<int> states, bool down, Func<int,int> draw, bool npc = false) =>
                        new(0, 0, 0, 20, false, 0, new CastEffect[] { new CastContact(0, 20, 0, 0, 1) });
                    public float ActorRadius(int template) => 0;
                    public float GroundSpeed(int template, int column) => 1;
                    public bool HasWeapons(byte[] save, int flags) => true;
                    public int NpcPhysicalDamage(int power, int level, CastContact hit, byte[] target) => 0;
                    public int PhysicalDamage(byte[] source, CastContact hit, int? template, byte[] target,
                        IEnumerable<ushort> groups) => {{revision * 5}};
                    public RecoveryRules Recovery => throw new NotSupportedException();
                }
                """);
            double now = 100;
            var saves = new OfflineControlPlane();
            using var game = new OnlineGame(saves, now: () => now, draw: _ => 0);
            game.Combat.World.Maps = new FieldMapFixture();
            GatewayCharacters.Seed(saves, "skillmod", 403, 6, 10);
            GatewayCharacters.Learn(saves, 403, 4001);
            var player = new OnlinePlayer
            {
                CharacterId = 403, AccountId = OfflineCharacters.AccountId("skillmod"), UsesNativeWorldFeatures = false
            };
            Check.True(game.Enter(player, saves.ReadSave("403")!, 60) != null);
            Write(1);
            var v1 = await Build(game.Modules, project);
            game.Combat.SkillModule = v1.Id;
            game.Step(now, 60);
            var npc = game.Combat.World.Npcs.Single();
            Check.True(game.Cast(player, new(4001, (ushort)npc.ObjectId), 60).Any(d => d.Message is SkillStart));
            now += .05;
            game.Step(now, 60);
            Check.Equal(25, npc.Actor.Health);
            Write(2);
            _ = await Build(game.Modules, project);
            now += .05;
            game.Step(now, 60);
            Check.True(game.Modules.ReleasedContext(v1.Id, v1.Version) == null);
            now += .5;
            game.Step(now, 60);
            Check.Equal(20, npc.Actor.Health);
            Check.True(game.Modules.ReleasedContext(v1.Id, v1.Version) != null);
            Check.True(game.Cast(player, new(4001, (ushort)npc.ObjectId), 60).Any(d => d.Message is SkillStart));
            game.Step(now += .05, 60);
            game.Step(now += .5, 60);
            Check.Equal(10, npc.Actor.Health);
        }
        finally { root.Delete(true); }
    }
}
