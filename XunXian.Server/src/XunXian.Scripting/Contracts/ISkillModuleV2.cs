using System.Collections.Immutable;

namespace XunXian.Scripting.Modules;

public interface ISkillModuleV2 : IWorldModule
{
    ImmutableDictionary<Gameplay.Skills.SkillKey, Gameplay.Skills.CompiledSkill> Skills { get; }
    Gameplay.Skills.ISkillBehavior? GetBehavior(Gameplay.Skills.SkillKey key);
}
