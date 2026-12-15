namespace Server;

public sealed partial class World
{
    const int MaxBagCapacity = 32;
    const string InvalidEntry = "loadout:InvalidEntry";
    readonly Dictionary<ushort, RoleLoadout> loadouts = new();

    sealed record Starter(ushort Model, ushort Career, ushort MaxHealth, ushort Health,
        ushort MaxEnergy, ushort BasePower, ushort Weapon, ushort WeaponPower,
        ushort Outfit, ushort Consumable, ushort Quantity, ushort Restored)
    {
        public bool ValidStats => Model != 0 && Career != 0 && Health > 0 && Health <= MaxHealth
            && BasePower + WeaponPower <= ushort.MaxValue;
    }

    static Starter ParseStarter(string[] w, int i) => new(
        U(w[i]), U(w[i + 1]), U(w[i + 2]), U(w[i + 3]), U(w[i + 4]), U(w[i + 5]),
        U(w[i + 6]), U(w[i + 7]), U(w[i + 8]), U(w[i + 9]), U(w[i + 10]), U(w[i + 11]));

    static byte BagNumber(string word)
    {
        ushort value = U(word);
        Require(value <= byte.MaxValue);
        return (byte)value;
    }

    // Declaration order matches the Rust slot ordering used by the bag response.
    enum SlotType { Bag, Weapon, Outfit, Equipment }
    readonly record struct Slot(SlotType Type, ushort Index = 0) : IComparable<Slot>
    {
        public static readonly Slot Weapon = new(SlotType.Weapon);
        public static readonly Slot Outfit = new(SlotType.Outfit);
        public static Slot Bag(ushort index) => new(SlotType.Bag, index);
        public static Slot Parse(string word) => word switch
        {
            "weapon" => Weapon,
            "outfit" => Outfit,
            _ when word.StartsWith("equip-", StringComparison.Ordinal) => new(SlotType.Equipment, U(word[6..])),
            _ => Bag(BagNumber(word))
        };

        public int CompareTo(Slot other) => Type == other.Type ? Index.CompareTo(other.Index) : Type.CompareTo(other.Type);
        public bool Valid(int capacity) => Type switch
        {
            SlotType.Bag => Index < capacity,
            SlotType.Equipment => Index >= 512,
            _ => true
        };
        public bool Accepts(Item item) => Type == SlotType.Bag || item.Kind == ToString();
        public override string ToString() => Type switch
        {
            SlotType.Bag => Index.ToString(),
            SlotType.Weapon => "weapon",
            SlotType.Outfit => "outfit",
            _ => $"equip-{Index}"
        };
    }

    sealed record Item(string Kind, ushort Template, ushort Quantity = 1, ushort Wear = 0,
        ushort MaxWear = 0, bool Bound = false, bool Timed = false)
    {
        public string Fields => $"{Template} {Quantity} {Wear} {MaxWear} {(Bound ? 1 : 0)} {(Timed ? 1 : 0)}";
    }

    sealed record LoadoutDefinition(int X, int Y, byte Capacity, bool PreciseSpawn,
        ushort Items, ushort Attributes, ushort Skills, ushort Shortcuts, Starter Base);

    sealed class RoleLoadout
    {
        public readonly LoadoutDefinition Definition;
        public float[]? Anchor;
        public readonly SortedDictionary<Slot, Item> Items = new();
        public readonly SortedDictionary<ushort, int> Attributes = new();
        public readonly SortedSet<ushort> Skills = new();
        public readonly SortedDictionary<ushort, (ushort Kind, ushort Action)> Shortcuts = new();

        public int EntryCount => Items.Count + Attributes.Count + Skills.Count + Shortcuts.Count + (Anchor == null ? 0 : 1);
        public RoleLoadout(LoadoutDefinition definition) => Definition = definition;

        public void SetAnchor(float[] xyz)
        {
            Require(Definition.PreciseSpawn && float.IsFinite(xyz[1])
                && Math.Round((double)xyz[0], MidpointRounding.AwayFromZero) == Definition.X
                && Math.Round((double)xyz[2], MidpointRounding.AwayFromZero) == Definition.Y, InvalidEntry);
            // Position3 stores the original bits, including the sign of zero.
            if (Anchor != null)
                Require(Anchor.Select(BitConverter.SingleToInt32Bits).SequenceEqual(
                    xyz.Select(BitConverter.SingleToInt32Bits)), "loadout:ConflictingEntry");
            else Anchor = xyz;
        }

        public void AddItem(Slot slot, Item item, Slot? equipment)
        {
            Require(slot.Valid(Definition.Capacity) && slot.Accepts(item) && item.Template != 0
                && item.Quantity > 0 && item.Wear <= item.MaxWear
                && (equipment == null || (equipment.Value.Valid(Definition.Capacity) && item.Quantity == 1)), InvalidEntry);
            AddEntry(Items, slot, item, Definition.Items);
        }

        public void RequireComplete()
        {
            Require(Items.Count == Definition.Items && (!Definition.PreciseSpawn || Anchor != null)
                && Attributes.Count == Definition.Attributes && Skills.Count == Definition.Skills
                && Shortcuts.Count == Definition.Shortcuts, "loadout:Incomplete");
            Require(Shortcuts.Values.All(s => s.Kind != 2 || Skills.Contains(s.Action)), InvalidEntry);
        }
    }

    static void AddEntry<K, V>(SortedDictionary<K, V> entries, K key, V value, int limit) where K : notnull
    {
        if (entries.TryGetValue(key, out var existing))
        {
            Require(EqualityComparer<V>.Default.Equals(existing, value), "loadout:ConflictingEntry");
            return;
        }
        Require(entries.Count < limit, "loadout:TooManyEntries");
        entries.Add(key, value);
    }

    RoleLoadout GetLoadout(ushort id) => loadouts.TryGetValue(id, out var data) ? data : throw Error("loadout:Unknown");

    string Loadout(string[] w)
    {
        Require(w.Length >= 2);
        var id = U(w[1]);
        int before = loadouts.GetValueOrDefault(id)?.EntryCount ?? -1;
        switch (w[0])
        {
            case "define-loadout" when w.Length == 22:
            {
                var d = new LoadoutDefinition(I(w[2]), I(w[3]), BagNumber(w[4]), Flag(w[5]),
                    U(w[6]), U(w[7]), U(w[8]), U(w[9]), ParseStarter(w, 10));
                if (loadouts.TryGetValue(id, out var current))
                {
                    Require(current.Definition == d, "loadout:ConflictingDefinition");
                    break;
                }
                Require(id != 0 && d.Capacity is >= 1 and <= MaxBagCapacity && d.Items != 0
                    && d.Base.ValidStats && (d.Base.Restored == 0 || d.Base.Consumable != 0), "loadout:InvalidDefinition");
                loadouts.Add(id, new RoleLoadout(d));
                break;
            }
            case "loadout-spawn" when w.Length == 5:
            {
                var xyz = new[] { F(w[2]), F(w[3]), F(w[4]) };
                GetLoadout(id).SetAnchor(xyz);
                break;
            }
            case "loadout-item" when w.Length == 10:
            {
                var slot = Slot.Parse(w[2]);
                Slot? equipment = w[3] switch
                {
                    "consumable" or "passive" => null,
                    "weapon" or "outfit" => Slot.Parse(w[3]),
                    _ when w[3].StartsWith("equip-", StringComparison.Ordinal) => Slot.Parse(w[3]),
                    _ => throw Error()
                };
                var item = new Item(equipment?.ToString() ?? w[3], U(w[4]), U(w[5]), U(w[6]), U(w[7]), Flag(w[8]), Flag(w[9]));
                GetLoadout(id).AddItem(slot, item, equipment);
                break;
            }
            case "loadout-attribute" when w.Length == 4:
            {
                var key = U(w[2]);
                var value = I(w[3]);
                var data = GetLoadout(id);
                AddEntry(data.Attributes, key, value, data.Definition.Attributes);
                break;
            }
            case "loadout-skill" when w.Length == 3:
            {
                var skill = U(w[2]);
                var data = GetLoadout(id);
                Require(skill != 0, InvalidEntry);
                Require(data.Skills.Contains(skill) || data.Skills.Count < data.Definition.Skills, "loadout:TooManyEntries");
                data.Skills.Add(skill);
                break;
            }
            case "loadout-shortcut" when w.Length == 5:
            {
                var slot = U(w[2]);
                var shortcut = (Kind: U(w[3]), Action: U(w[4]));
                var data = GetLoadout(id);
                Require(shortcut.Kind != 0 && shortcut.Action != 0, InvalidEntry);
                AddEntry(data.Shortcuts, slot, shortcut, data.Definition.Shortcuts);
                break;
            }
            default: throw Error();
        }
        duplicate = before == loadouts[id].EntryCount;
        return "";
    }

    (int X, int Y, Role Role) CreateRole(string[] w)
    {
        if (w.Length == 4 && w[0] == "create-configured")
        {
            var data = GetLoadout(U(w[3]));
            data.RequireComplete();
            var d = data.Definition;
            return (d.X, d.Y, new Role(d.Base, data));
        }
        Require(w.Length == 17 && w[0] == "create");
        int x = I(w[3]), y = I(w[4]);
        var s = ParseStarter(w, 5);
        Require(s.ValidStats && s.Weapon != 0 && s.Outfit != 0 && s.Consumable != 0
            && s.Quantity != 0 && s.Restored != 0, "role:InvalidStarterProfile");
        return (x, y, new Role(s));
    }

    sealed class Role
    {
        public readonly Starter Base;
        public readonly int Capacity;
        public readonly float[]? Anchor;
        public readonly SortedSet<ushort>? Skills;
        public readonly SortedDictionary<Slot, Item> Items = new();
        public readonly SortedDictionary<ushort, int> Attributes = new();
        public readonly SortedDictionary<ushort, (ushort Kind, ushort Action)> Shortcuts = new();
        public ushort Model => Base.Model;
        public ushort Career => Base.Career;
        public ushort Level = 1;
        public ushort Health, Energy;
        public ulong Experience, Currency;
        public bool OutfitVisible = true;
        public ushort Weapon => Items.TryGetValue(Slot.Weapon, out var item) ? item.Template : (ushort)0;
        public ushort Outfit => OutfitVisible && Items.TryGetValue(Slot.Outfit, out var item) ? item.Template : (ushort)0;
        public ushort Power => (ushort)(Base.BasePower + (Weapon != 0 && Weapon == Base.Weapon ? Base.WeaponPower : 0));

        public Role(Starter starter, RoleLoadout? data = null)
        {
            Base = starter;
            Health = starter.Health;
            Energy = starter.MaxEnergy;
            Capacity = data?.Definition.Capacity ?? MaxBagCapacity;
            if (data == null)
            {
                Items.Add(Slot.Weapon, new Item("weapon", starter.Weapon));
                Items.Add(Slot.Outfit, new Item("outfit", starter.Outfit));
                Items.Add(Slot.Bag(0), new Item("consumable", starter.Consumable, starter.Quantity));
                return;
            }
            Anchor = data.Anchor?.ToArray();
            Items = new(data.Items);
            Attributes = new(data.Attributes);
            Skills = new(data.Skills);
            Shortcuts = new(data.Shortcuts);
        }

        public void AddQuestItem(ushort quest, ushort template)
        {
            for (ushort i = 0; i < Capacity; i++)
            {
                var slot = Slot.Bag(i);
                if (Items.ContainsKey(slot)) continue;
                Items.Add(slot, new Item($"quest-{quest}", template, Bound: true));
                return;
            }
            throw Error("trial:InventoryFull");
        }

        public void RemoveQuestItem(ushort quest, ushort template)
        {
            var kind = $"quest-{quest}";
            foreach (var (slot, item) in Items)
            {
                if (item.Template != template || item.Kind != kind) continue;
                Items.Remove(slot);
                return;
            }
            throw Error("trial:QuestItemMissing");
        }

        public Item GetItem(Slot slot) => Items.TryGetValue(slot, out var item) ? item : throw Error("role:EmptySlot");

        public void MoveItem(Slot from, Slot to)
        {
            Require(from.Valid(Capacity) && to.Valid(Capacity), "role:InvalidSlot");
            var item = GetItem(from);
            if (from == to) return;
            Items.TryGetValue(to, out var displaced);
            Require(to.Accepts(item) && (displaced == null || from.Accepts(displaced)), "role:IncompatibleSlot");
            Items[to] = item;
            if (displaced == null) Items.Remove(from);
            else Items[from] = displaced;
        }

        public void UseItem(Slot slot)
        {
            Require(slot.Valid(Capacity), "role:InvalidSlot");
            var item = GetItem(slot);
            Require(item.Kind == "consumable" && item.Template == Base.Consumable && Base.Restored != 0, "role:NotUsable");
            Require(Health != Base.MaxHealth, "role:HealthFull");
            Health = (ushort)Math.Min(Base.MaxHealth, Health + Base.Restored);
            if (item.Quantity == 1) Items.Remove(slot);
            else Items[slot] = item with { Quantity = (ushort)(item.Quantity - 1) };
        }
    }

    string RoleQuery(string[] w, Actor a)
    {
        var r = a.Role;
        if (w[0] == "role-action")
        {
            switch (w)
            {
                case [_, _, _, _, _, "bag-move", var from, var to]: r.MoveItem(Slot.Parse(from), Slot.Parse(to)); break;
                case [_, _, _, _, _, "outfit", var visible]: r.OutfitVisible = Flag(visible); break;
                case [_, _, _, _, _, "use", var slot]: r.UseItem(Slot.Parse(slot)); break;
                case [_, _, _, _, _, "debit", var amount]:
                    var debit = L(amount);
                    Require(debit != 0);
                    Require(debit <= r.Currency, "role:InsufficientBoundCurrency");
                    r.Currency -= debit;
                    break;
                default: throw Error();
            }
            return "";
        }
        if (w.Length == 4 && w[0] == "item") return r.GetItem(Slot.Parse(w[3])).Fields;
        Require(w.Length == 3);
        return w[0] switch
        {
            "role" => $"{a.Revision} {a.X} {a.Y} {r.Level} {r.Health} {r.Energy} {r.Power} {r.Experience} {r.Currency} {r.Base.MaxHealth} {r.Base.MaxEnergy}",
            "bag" => string.Join(" ", r.Items.Select(p => $"{p.Key}:{p.Value.Template}:{p.Value.Quantity}:{p.Value.Kind}")),
            "attributes" => string.Join(" ", r.Attributes.Select(p => $"{p.Key}:{p.Value}")),
            "bag-capacity" => r.Capacity.ToString(),
            "spawn-anchor" => r.Anchor == null ? "none" : string.Join(" ", r.Anchor.Select(TrialFloat)),
            "skills" => r.Skills == null ? "" : string.Join(" ", r.Skills),
            "shortcuts" => string.Join(" ", r.Shortcuts.Select(p => $"{p.Key}:{p.Value.Kind}:{p.Value.Action}")),
            _ => throw Error()
        };
    }
}
