using System.Globalization;
using System.Text;
using XunXian.Gameplay.Combat;
using XunXian.Gameplay.Skills;
using XunXian.Resources.Tables;

namespace Server;

static class CombatEffectsParityTests
{
    [Test]
    static void combat_state_duration_uses_category_live_resistance_and_recipient_cap()
    {
        var context = Context(new()
        {
            [205] = [Row(1, (4, "1")), Row(2, (4, "2"), (8, "350")), Row(3, (4, "3")),
                Row(4, (4, "4")), Row(5, (4, "5"))],
        });
        context.EffectsByGroup[10] = Effect(10, modifiers: new() { [(0, 9)] = 50 });
        var active = Active((10, 5));
        var draws = new List<int>();
        context.ResistanceDraw = limit => { draws.Add(limit); return draws.Count == 1 ? 0 : limit - 1; };
        Check.Equal((2, 1), CombatEffectMath.StateDuration(context, 1, 3, active, 4));
        Check.True(draws.SequenceEqual([100, 100]));
        draws.Clear();
        Check.Equal((3, 0), CombatEffectMath.StateDuration(context, 1, 3, active, 5));
        Check.True(draws.SequenceEqual([100]));
        draws.Clear();
        Check.Equal((2, 0), CombatEffectMath.StateDuration(context, 1, 2, active, 4));
        Check.Equal((10, 0), CombatEffectMath.StateDuration(context, 5, 10, active, 4));
        Check.Equal((int.MaxValue, 0), CombatEffectMath.StateDuration(context, 1, int.MaxValue, active, 4));
        Check.Equal(0, draws.Count);

        context.ResistanceDraw = _ => 40;
        Check.Equal((10, 0), CombatEffectMath.StateDuration(context, 2, 10, active, 4, 350, [0, 500, 0, 0], true));
        Check.Equal((6, 4), CombatEffectMath.StateDuration(context, 2, 10, active, 4, 350, [0, 500, 0, 0]));
        Check.Equal((10, 0), CombatEffectMath.StateDuration(context, 3, 10, active, 4, 0, [0, 0, 0, 50]));
        Check.Equal((6, 4), CombatEffectMath.StateDuration(context, 4, 10, active, 4, 0, [0, 0, 0, 50]));
        context.ResistanceDraw = null;
        Check.Equal((10, 0), CombatEffectMath.StateDuration(context, 2, 10, active, 4, 350, [0, 500, 0, 0]));
    }

    [Test]
    static void combat_attribute_stack_caps_rejects_and_decays_from_original_deadline()
    {
        string Layer(int id, string priority, string marker, string before = "", string after = "") =>
            Row(id, (4, "4"), (6, "9"), (7, priority), (13, "1"), (14, before), (15, after), (16, marker));
        var context = Context(new()
        {
            [205] = [Layer(1, "5", "*", "1*2*3", "2*3*3"), Layer(2, "5", "1"),
                Layer(3, "5", "2"), Layer(4, "6", ""), Layer(5, "5", "")],
        });
        var stack = AttributeStack.Read(context.Manager, 1, group => Effect(group, 9, 4, 3), timedEnd: true);
        var active = Active((1, 10));
        Check.True(!stack.Apply(context, active, 1, _ => null));
        Check.Equal((1, 10d), active[1]);
        Check.Equal(0, context.EffectsByGroup.Count);
        foreach (int expected in new[] { 2, 3, 3 })
        {
            Check.True(stack.Apply(context, active, 1, _ => (2, 11d)));
            Check.Equal(expected, active.Keys.Single());
            Check.Equal((2, 11d), active[expected]);
        }
        Check.True(stack.Decay(3, 11, 10.99) is null);
        Check.True(stack.Decay(3, 11, 11) is { } second && (second.Effect.Group, second.Start, second.Deadline) == (2, 11d, 14d));
        Check.True(stack.Decay(3, 11, 14) is { } first && (first.Effect.Group, first.Start, first.Deadline) == (1, 14d, 17d));
        Check.True(stack.Decay(3, 11, 17) is null);

        active = Active((1, 1), (4, 10));
        Check.True(stack.Select(context.Manager, active, 1) is null);
        active = Active((2, 1), (5, 10), (99, 10));
        Check.True(stack.Apply(context, active, 1, _ => (3, 4d)));
        Check.True(active.Keys.Order().SequenceEqual([1, 99]));
    }

    [Test]
    static void combat_dispel_cursor_routes_start_hit_finish_interrupt_and_handoff()
    {
        var context = Context(new());
        var first = Method(10, 4, [Trigger(0, 20006, 0, 0, 1), Trigger(0, 20006, 1, 0, 2),
            Trigger(2, 20006, 0, 2, 3), Trigger(4, 20006, 0, 0, 4), Trigger(5, 20006, 0, 0, 5),
            Trigger(4, 10006, 0, 0, 0, "30")]);
        var skipped = Method(20, 0, [Trigger(0, 20006, 0, 0, 6)]);
        var branch = Method(30, 2, [Trigger(0, 20006, 0, 0, 7), Trigger(4, 20006, 0, 0, 8),
            Trigger(5, 20006, 0, 0, 9), Trigger(0, 10006, 0, 1, 0)]);
        static int ResolveLimit(string raw) => TableReader.ParseInt(raw);
        var methods = MethodDispels.Compile(context, new SkillDefinition(196, 1, [], [first, skipped, branch]), ResolveLimit);
        Check.Equal<int?>(2, methods[0].NextSlot);
        Check.Equal(0, methods[2].Finish.Count);
        Check.Equal(1, methods[2].Decision.Count);
        var cursor = new DispelCursor(methods, 0.5);
        var active = Active(Enumerable.Range(1, 9).Select(id => (id, 20d)).ToArray());
        cursor.Enter(context, active, 0, 10);
        Check.Equal(12d, cursor.Until);
        Check.True(!active.ContainsKey(1) && active.ContainsKey(2) && active.ContainsKey(3));
        Check.Equal(1, MethodDispels.OnHit(context, first, ResolveLimit).Single().Apply(context, active));
        Check.True(!active.ContainsKey(3));
        cursor.Advance(context, active, 11);
        Check.Equal<int?>(0, cursor.Slot);
        cursor.Advance(context, active, 12);
        Check.Equal<int?>(2, cursor.Slot);
        Check.Equal(13d, cursor.Until);
        Check.True(!active.ContainsKey(4) && !active.ContainsKey(7) && active.ContainsKey(5) && active.ContainsKey(6));
        cursor.Advance(context, active, 12.5, interrupted: true);
        Check.Equal<int?>(null, cursor.Slot);
        Check.True(!active.ContainsKey(8) && !active.ContainsKey(9));

        active = Active((4, 20), (5, 20), (7, 20));
        cursor.Enter(context, active, 0, 10);
        cursor.Advance(context, active, 11, interrupted: true);
        Check.True(active.Keys.SequenceEqual([7]));
        active = Active((4, 20), (5, 20), (7, 20));
        cursor.Enter(context, active, 0, 10);
        cursor.Advance(context, active, 12, handoff: true);
        Check.Equal<int?>(null, cursor.Slot);
        Check.True(active.Keys.Order().SequenceEqual([5, 7]));
        active = Active((8, 20), (9, 20));
        cursor.Enter(context, active, 2, 10);
        cursor.Advance(context, active, 11);
        Check.True(active.Keys.Order().SequenceEqual([8, 9]));
    }

    [Test]
    static void combat_loss_timer_preserves_instance_and_final_pulse_before_renewal()
    {
        var pulse = new VitalLoss(2, 15, 20, 33, Percent: true, Control: false);
        Check.Equal((15, 10, 9), pulse.Amounts(103, 53, 29));
        Check.Equal((16777216, 20, 33), (pulse with { Health = 16777217, Percent = false }).Amounts(0, 0, 0));
        var entry = new LossTimerEntry(1, 14);
        var renewal = new LossTimerRenewal(2, 5, pulse);
        var timer = LossTimer.Start(pulse, entry, 10, renewal: renewal);
        Check.Equal(2, timer.IntervalSeconds);
        Check.Equal(3d, timer.Remaining(11));
        Check.True(!timer.IsDue(entry, 11.99) && timer.IsDue(entry, 12));
        Check.True(!timer.IsDue(entry with { }, 12));
        var first = timer.Advance();
        Check.Equal<VitalLoss?>(pulse, first.Pulse);
        Check.True(first.Renewal is null && first.Next is { Due: 14 });
        var final = first.Next!.Advance();
        Check.Equal<LossTimerRenewal?>(renewal, final.Renewal);
        Check.Equal<VitalLoss?>(pulse, final.Pulse);
        Check.True(final.Next is null);

        var shortened = LossTimer.Start(pulse, new LossTimerEntry(1, 13), 10, renewal: renewal).Advance().Next!;
        Check.True(shortened is { Due: 13, Loss: null });
        var expired = shortened.Advance();
        Check.True(expired.Pulse is null && expired.Renewal == renewal);
        Check.True(LossTimer.Start(pulse, new LossTimerEntry(1, 13), 10).Advance().Next is null);
        var successor = new AttributeStack(Effect(3), new Dictionary<int, CombatEffectSpec>(), 0, 0,
            new Dictionary<int, CombatEffectSpec>());
        var transition = LossTimer.Start(null, entry, 10, successor).Advance();
        Check.True(transition.Pulse is null && transition.Successor == successor);
        Check.True(new LossTimer(pulse with { IntervalSeconds = 0 }, null, 12).IsDue(null, 12));
    }

    [Test]
    static void combat_traits_and_effect_exclusions_respect_parameters_and_deadlines()
    {
        var context = Context(new()
        {
            [203] = [Row(1, (8, "1")), Row(2, (7, "1")), Row(3, (9, "1"), (31, "1")),
                Row(4, (2, "1"), (3, "1"), (36, "5")), Row(5, (29, "3")), Row(6, (17, "-1")),
                Row(7, (17, "100001")), Row(8, (36, "5"))],
            [204] = [Row(1, (3, "1")), Row(2, (3, "2")), Row(3, (3, "3")), Row(4, (3, "4"), (4, "6")),
                Row(5, (3, "5"), (4, "2")), Row(6, (3, "6")), Row(7, (3, "7")), Row(8, (3, "8"), (4, "0"))],
            [205] = [Row(1, (3, "1")), Row(2, (3, "2")), Row(3, (3, "3")), Row(4, (3, "4")),
                Row(5, (3, "5")), Row(6, (3, "6")), Row(7, (3, "7")), Row(8, (3, "8")),
                Row(10, (4, "2")), Row(11, (4, "3"))],
            [208] = [Row(1, (2, "10"))],
        });
        var active = Active((1, 5));
        Check.True(CombatEffectMath.BlocksMotion(context, active, 4) && !CombatEffectMath.BlocksCast(context, active, 4));
        active = Active((2, 5));
        Check.True(!CombatEffectMath.BlocksMotion(context, active, 4) && CombatEffectMath.BlocksCast(context, active, 4));
        active = Active((3, 5), (10, 4));
        var exceptions = new HashSet<int> { 10 };
        Check.True(CombatEffectMath.BlocksMotion(context, active, 4));
        Check.True(!CombatEffectMath.BlocksCast(context, active, 3, exceptions));
        Check.True(CombatEffectMath.BlocksCast(context, active, 4, exceptions));
        Check.True(CombatEffectMath.ResistsPosture(context, active, 4) && !CombatEffectMath.ResistsPosture(context, active, 5));

        context.SkillTraits[100] = 1 << 6;
        context.SkillTraits[101] = 1 << 5;
        context.CastForbidden[101] = exceptions;
        active = Active((4, 5), (8, 5), (10, 4));
        Check.Equal(0xDD, CombatEffectMath.TraitRejection(context, active, 100, 3, (_, _, _) => throw new Exception()));
        Check.Equal(0, CombatEffectMath.TraitRejection(context, active, 101, 3));
        Check.Equal(0x52E, CombatEffectMath.SkillRejectionCode(context, active, 101, 3,
            (key, physical, spell) => key == 101 && physical && spell ? 0x52E : 0));
        Check.Equal(0xDD, CombatEffectMath.SkillRejectionCode(context, active, 101, 3));
        Check.Equal(0, CombatEffectMath.SkillRejectionCode(context, active, 101, 4));

        Check.True(CombatEffectMath.ResistsEffect(context, Active((5, 5)), 10, 4));
        Check.True(!CombatEffectMath.ResistsEffect(context, Active((5, 5)), 11, 4));
        Check.True(CombatEffectMath.ResistsEffect(context, Active((6, 5)), 6, 4));
        Check.True(!CombatEffectMath.ResistsEffect(context, Active((6, 5)), 6, 5 - CombatEffectMath.ContactEpsilon / 2));
        Check.True(!CombatEffectMath.ResistsEffect(context, Active((7, 5)), 10, 4));
        Check.True(CombatEffectMath.ResistsEffect(context, Active((7, 5)), 11, 4));
    }

    [Test]
    static void combat_incoming_bonus_and_maximum_health_keep_python_operation_order()
    {
        var context = Context(new());
        context.EffectsByGroup[1] = Effect(1, 9, modifiers: new()
        {
            [(1, 36)] = 1379, [(1, 70)] = -2847, [(0, 1)] = 3, [(1, 1)] = 2500, [(0, 4)] = 7, [(1, 4)] = 1234,
        });
        context.EffectsByGroup[2] = Effect(2, 9, modifiers: new() { [(1, 38)] = 701 });
        context.EffectsByGroup[3] = Effect(3, 8);
        Check.Equal(-1185, CombatEffectMath.IncomingBonus(context, [1], [2], 123));
        Check.Equal(153, CombatEffectMath.MaximumHealth(context, 100, [1]));
        Check.Equal(210, CombatEffectMath.MaximumHealth(context, 100, [1], body: 20));
        Check.Equal(-2, CombatEffectMath.MaximumHealth(context, -38, [1], body: 0));

        var active = Active((1, 2), (2, 3), (3, 4), (4, 5));
        CombatEffectMath.ReplaceEffect(context, active, Effect(5, 9));
        Check.True(active.Keys.Order().SequenceEqual([3, 4]));
    }

    private static CombatEffectSpec Effect(int group, int family = 0, int category = 0, int duration = 10,
        Dictionary<(int, int), int>? modifiers = null) => new(group, family, category, duration, modifiers ?? [], new HashSet<int>());

    private static Dictionary<int, (int Serial, double Deadline)> Active(params (int Group, double Deadline)[] entries) =>
        entries.ToDictionary(entry => entry.Group, entry => (entry.Group, entry.Deadline));

    private static string[] Cells(int id, params (int Column, string Value)[] fields)
    {
        var cells = Enumerable.Repeat(string.Empty, 40).ToArray();
        cells[0] = id.ToString(CultureInfo.InvariantCulture);
        cells[^1] = "0";
        foreach (var (column, value) in fields) cells[column] = value;
        return cells;
    }

    private static string Row(int id, params (int Column, string Value)[] fields) => string.Join('\t', Cells(id, fields));

    private static SkillMethod Method(int id, int frames, string[][] events) =>
        new(id, Cells(id, (6, frames.ToString(CultureInfo.InvariantCulture))), events);

    private static string[] Trigger(int phase, int type, int frame, int recipient, int group, string arg7 = "1") =>
        Cells(0, (1, phase.ToString(CultureInfo.InvariantCulture)), (2, type.ToString(CultureInfo.InvariantCulture)),
            (3, frame.ToString(CultureInfo.InvariantCulture)), (4, recipient.ToString(CultureInfo.InvariantCulture)),
            (5, "0"), (6, group.ToString(CultureInfo.InvariantCulture)), (7, arg7));

    private static CombatEffectContext Context(Dictionary<int, string[]> tables)
    {
        var resources = tables.ToDictionary(table => $"t{table.Key}.txt", table => "h\n" + string.Join('\n', table.Value) + "\n");
        resources[TableReader.IndexFile] = "h\n" + string.Join('\n', tables.Keys.Select(id => $"t{id}\t{id}\tt{id}\t0\t1\t0\t0*3*4")) + "\n";
        return new CombatEffectContext(TableManager.Load(path => new ResourceBlob(path, "fixture", "", Encoding.UTF8.GetBytes(resources[path])), tables.Keys));
    }
}
