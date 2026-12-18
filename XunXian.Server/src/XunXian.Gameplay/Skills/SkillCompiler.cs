using System.Collections.Concurrent;
using System.Collections.Immutable;
using System.Globalization;
using XunXian.Resources.Tables;

namespace XunXian.Gameplay.Skills;

internal sealed class SkillCompiler(TableManager manager, SkillCatalog catalog)
{
    private readonly ConcurrentDictionary<(int Table, SkillKey Key, float Scale), CompiledSkill> compiled = new();

    public CompiledSkill Compile(int table, int skillId, int rank)
    {
        float scale = manager.Tables.TryGetValue(KnownTableIds.GlobalSetting, out var settings)
            ? Real(settings.Row(3).Cells, 1) : 1f;
        return Compile(table, new(skillId, rank), scale);
    }

    public ImmutableDictionary<SkillKey, CompiledSkill> CompileRanks(IEnumerable<SkillKey> keys, float metresPerYard)
    {
        ArgumentNullException.ThrowIfNull(keys);
        ValidateScale(metresPerYard);
        var result = ImmutableDictionary.CreateBuilder<SkillKey, CompiledSkill>();
        foreach (var key in keys.Distinct())
        {
            int table = SkillCatalog.GroupTables.SingleOrDefault(group =>
                manager.Tables.TryGetValue(group, out var rows) && rows.ByKey.ContainsKey(key.SkillId));
            if (table == 0) throw new InvalidDataException($"skill {key.SkillId} has no method group");
            result.Add(key, Compile(table, key, metresPerYard));
        }
        return result.ToImmutable();
    }

    private CompiledSkill Compile(int table, SkillKey key, float metresPerYard)
    {
        ArgumentOutOfRangeException.ThrowIfLessThan(key.Rank, 1);
        ValidateScale(metresPerYard);
        return compiled.GetOrAdd((table, key, metresPerYard), input =>
            CompileDefinition(catalog.GetDefinition(input.Table, input.Key.SkillId), input.Key, input.Scale));
    }

    private static void ValidateScale(float metresPerYard)
    {
        if (!float.IsFinite(metresPerYard) || metresPerYard <= 0)
            throw new ArgumentOutOfRangeException(nameof(metresPerYard));
    }

    private CompiledSkill CompileDefinition(SkillDefinition definition, SkillKey key, float scale)
    {
        if (definition.Methods.Count == 0) throw new InvalidDataException($"skill {key.SkillId} has no methods");
        var slots = new Dictionary<int, int>();
        for (int slot = 0; slot < definition.Methods.Count; slot++)
            slots.TryAdd(definition.Methods[slot].Key, slot);

        var methods = ImmutableArray.CreateBuilder<CompiledMethod>(definition.Methods.Count);
        var diagnostics = ImmutableArray.CreateBuilder<CompiledMethodDiagnostic>();
        for (int slot = 0; slot < definition.Methods.Count; slot++)
            methods.Add(CompileMethod(definition, key, scale, slot, slots, diagnostics));

        var group = definition.Group;
        uint flags = Flags(group, 5);
        return new(key, flags, 0, checked((ushort)Number(group, 20)), RankValue(key, Number(group, 21), 13),
            Number(group, 10), (flags & 2) != 0, methods.MoveToImmutable(), diagnostics.ToImmutable());
    }

    private CompiledMethod CompileMethod(SkillDefinition definition, SkillKey key, float scale, int slot,
        IReadOnlyDictionary<int, int> slots, ImmutableArray<CompiledMethodDiagnostic>.Builder diagnostics)
    {
        var method = definition.Methods[slot];
        var row = method.Row;
        var group = definition.Group;
        int frames = method.Frames;
        var events = new List<CompiledSkillEvent>();
        var jumps = new List<SkillJump>();
        var costs = ImmutableArray.CreateBuilder<SkillCost>();
        SkillEventTime? payment = null;

        void Report(int code, string reason) => diagnostics.Add(new(slot, method.Key, code, reason));
        void AddCost(SkillResource resource, int column, int rankColumn)
        {
            try
            {
                int amount = RankValue(key, Number(row, column), rankColumn);
                if (amount > 0) costs.Add(new(resource, amount));
                else if (amount < 0) Report(20013, $"unsupported {resource} cost formula in column {column}: {amount}");
            }
            catch (Exception ex) when (ex is KeyNotFoundException or FormatException or OverflowException)
            {
                Report(20013, $"invalid {resource} cost in column {column}: {ex.Message}");
            }
        }

        AddCost(SkillResource.Stamina, 37, 0);
        AddCost(SkillResource.Mana, 39, 11);
        AddCost(SkillResource.Rage, 40, 12);
        if (Number(row, 50) != 0) Report(20013, "resource attribute 25 has no compiled resource kind");

        for (int order = 0; order < method.Events.Length; order++)
        {
            var trigger = method.Events[order];
            int code = Number(trigger, 2);
            if (code is >= 30000 and < 40000) continue;
            if (code is not (10001 or 10002 or 10006 or 20006 or 20010 or 20013 or 20014 or 20018))
            {
                Report(code, "event is not migrated");
                continue;
            }
            try
            {
                int phase = Number(trigger, 1), offset = Number(trigger, 3), mode = Number(trigger, 4);
                if (phase is not (0 or 4))
                {
                    Report(code, $"unsupported event phase {phase}");
                    continue;
                }
                var time = new SkillEventTime(phase == 4 ? SkillEventAnchor.MethodEnd : SkillEventAnchor.MethodStart, offset);
                switch (code)
                {
                    case 10001 when mode is 0 or 1 or 3 or 4:
                        CompileContact(key, method, trigger, time, order, (byte)mode, scale, events);
                        break;
                    case 10002:
                        events.Add(new CompiledSpawnUnit(time, order, code, mode));
                        break;
                    case 10006 when mode is 0 or 1 or 2 or 5 or 7 or 8 or 13:
                        int destination = Number(trigger, 7);
                        if (slots.TryGetValue(destination, out int destinationSlot))
                            jumps.Add(new(time, order, mode, Number(trigger, 5), destinationSlot));
                        else Report(code, $"jump destination method {destination} is not in the skill");
                        break;
                    case 20006:
                        events.Add(new CompiledDispel(time, order, Number(trigger, 5), Number(trigger, 6)));
                        break;
                    case 20010 when mode == 1:
                        events.Add(new CompiledRage(time, order, Number(trigger, 5)));
                        break;
                    case 20013:
                        if (payment.HasValue) Report(code, "multiple resource checkpoints in one method");
                        else payment = time;
                        break;
                    case 20014:
                        events.Add(new CompiledSummon(time, order, mode, Number(trigger, 5)));
                        break;
                    case 20018:
                        var (flight, delay) = ReadFlight(mode, frames);
                        events.Add(new CompiledSpawnUnit(time with { Frames = checked(time.Frames + delay) }, order,
                            code, mode, flight));
                        break;
                    default:
                        Report(code, $"unsupported event mode {mode}");
                        break;
                }
            }
            catch (Exception ex) when (ex is KeyNotFoundException or InvalidDataException or FormatException or OverflowException)
            {
                Report(code, ex.Message);
            }
        }

        if (!payment.HasValue && costs.Count > 0) payment = new(SkillEventAnchor.MethodEnd, 0);
        long Frame(SkillEventTime time) => (time.Anchor == SkillEventAnchor.MethodEnd ? (long)frames : 0) + time.Frames;
        return new(slot, method.Key, Flags(row, 8), frames, group.Length > 6 ? Number(group, 6) : method.TargetMask,
            group.Length > 23 ? Number(group, 23) : method.TargetMode, RankValue(key, Number(row, 10), 9) * scale,
            slot + 1 < definition.Methods.Count ? slot + 1 : null, payment, costs.ToImmutable(),
            events.OrderBy(effect => Frame(effect.Time)).ThenBy(effect => effect.Order).ToImmutableArray(),
            jumps.OrderBy(jump => Frame(jump.Time)).ThenBy(jump => jump.Order).ToImmutableArray());
    }

    private void CompileContact(SkillKey key, SkillMethod method, string[] trigger, SkillEventTime time, int order,
        byte mode, float scale, List<CompiledSkillEvent> events)
    {
        var row = method.Row;
        var hitStates = SkillCatalog.HitStateSlots(method);
        var state = hitStates.FirstOrDefault();
        ushort? group = state.Group == 0 ? null : checked((ushort)RankValue(key, state.Group, 15));
        var physical = DamageTerms(key, row, 31, 7, 15);
        var spell = DamageTerms(key, row, 33, 8, 16);
        if (mode == 3 && group is ushort selfGroup && state.Chance == 100 && physical == default && spell == default)
        {
            var children = StateGroupRow.Read(manager, selfGroup).ChildIds;
            if (children.Length == 0) throw new InvalidDataException($"state {selfGroup} has no data row");
            var data = StateDataRow.Read(manager, children[0]);
            events.Add(new CompiledState(time, order, mode, selfGroup, data.DurationSeconds, data.IntervalSeconds,
                Number(data.Row.Cells, 15)));
        }
        else
        {
            float reach = Number(trigger, 5) * scale;
            int arc = Number(trigger, 7);
            if (physical != default || spell == default)
                events.Add(new CompiledContact(time, order, mode, reach, arc, SkillDamageKind.Physical,
                    physical.Flat, physical.Percent, group, state.Chance));
            if (spell != default)
                events.Add(new CompiledContact(time, order, mode, reach, arc, SkillDamageKind.Spell,
                    spell.Flat, spell.Percent, physical == default ? group : null, physical == default ? state.Chance : 0));
        }
    }

    private (uint Flat, ushort Percent) DamageTerms(SkillKey key, string[] row, int column, int rankColumn, int talentColumn)
    {
        uint flat = checked((uint)RankValue(key, Number(row, column), rankColumn));
        int coefficient = Number(row, column + 1);
        if (coefficient < 0)
        {
            int talent = (int)(-(long)coefficient % 100000) - 10000;
            if (talent is <= 0 or >= 10000) throw new InvalidDataException($"unsupported talent reference {coefficient}");
            coefficient = TableReader.ParseInt(manager.Table(206).Row(talent).Cells[talentColumn].Split('*')[0]);
        }
        return (flat, checked((ushort)coefficient));
    }

    private (FlightSpec? Flight, int Delay) ReadFlight(int unitId, int methodFrames)
    {
        var unit = MethodUnitRow.Resolve(manager, unitId);
        foreach (int eventId in unit.EventIds)
        {
            var travel = manager.Table(unit.TriggerBankTableId).Row(eventId).Cells;
            if (Number(travel, 2) != 20017) continue;
            float speed = Number(travel, 4) / 10000f;
            int lifetime = unit.LifetimeFrames;
            var flight = new FlightSpec(speed > 0 ? speed : .01f, Interval: null,
                Lifetime: lifetime > 0 ? lifetime : Math.Max(1, methodFrames), RedirectOnArrival: false, EndOnTarget: true);
            return (flight, Number(travel, 3));
        }
        return (null, 0);
    }

    private int RankValue(SkillKey key, int value, int column) => value == -20001 && column != 0
        ? Number(manager.Table(209).Row(key.SkillId).Cells, checked(column + 13 * (key.Rank - 1))) : value;

    private static int Number(string[] row, int column) => column >= row.Length || string.IsNullOrWhiteSpace(row[column])
        ? 0 : TableReader.ParseInt(row[column]);

    private static float Real(string[] row, int column) => column >= row.Length || string.IsNullOrWhiteSpace(row[column])
        ? 0 : TableReader.ParseFloat(row[column]);

    private static uint Flags(string[] row, int column)
    {
        if (column >= row.Length || string.IsNullOrWhiteSpace(row[column])) return 0;
        return uint.TryParse(row[column], NumberStyles.Integer, CultureInfo.InvariantCulture, out uint flags)
            ? flags : unchecked((uint)TableReader.ParseInt(row[column]));
    }
}
