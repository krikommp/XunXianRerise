using System.Buffers.Binary;
using XunXian.Resources.Tables;
using XunXian.Resources.World;

namespace XunXian.Gameplay.Inventory;

public sealed record StarterGrant(
    int TemplateId,
    string Name,
    int Quantity,
    int GrantPosition,
    int FinalPosition,
    int Wear,
    int MaxWear,
    bool Bound,
    bool Timed,
    int? ExpandedBox);

public sealed record StarterInventoryPlan(
    int ModelId,
    int CareerId,
    int Level,
    IReadOnlyDictionary<int, int> InitialAttributes,
    int[] InitialSkills,
    (int Slot, int Kind, int Action)[] InitialShortcuts,
    IReadOnlyDictionary<int, int> InitialBoxCapacities,
    IReadOnlyDictionary<int, int> BoxCapacities1To10,
    StarterGrant[] Grants);

public static class StarterInventory
{
    public const int BoxTable = 39;
    public const int ItemTable = 41;
    public const int ModelTable = 141;
    public const int CareerTable = 153;
    public const int BagEquipmentCategory = 401;

    public static readonly IReadOnlyDictionary<int, int> EquipmentSlots = new Dictionary<int, int>
    {
        [100] = 1810, [101] = 1811, [102] = 1812, [203] = 1803,
        [300] = 1815, [303] = 1816, [305] = 1817, [306] = 1818, [307] = 1819,
    };

    public static readonly int[] PackSlots = [1820, 1821];

    public static readonly IReadOnlyDictionary<int, int> AvatarToggles = new Dictionary<int, int>
    {
        [298] = 1815, [299] = 1816, [300] = 1819, [301] = 1804,
    };

    public static byte[] PackStarterItemUnit(
        ushort templateId,
        ulong itemId,
        ushort position,
        ushort wear,
        ushort maxWear,
        ushort quantity,
        byte flags,
        uint createdTimestamp)
    {
        var unit = new byte[140];
        unit[0] = 1;
        unit[1] = 0;
        BinaryPrimitives.WriteUInt16LittleEndian(unit.AsSpan(2, 2), templateId);
        BinaryPrimitives.WriteUInt64LittleEndian(unit.AsSpan(4, 8), itemId);
        BinaryPrimitives.WriteUInt16LittleEndian(unit.AsSpan(12, 2), position);
        BinaryPrimitives.WriteUInt16LittleEndian(unit.AsSpan(14, 2), wear);
        BinaryPrimitives.WriteUInt16LittleEndian(unit.AsSpan(16, 2), maxWear);
        BinaryPrimitives.WriteUInt16LittleEndian(unit.AsSpan(18, 2), quantity);
        unit[20] = flags;
        BinaryPrimitives.WriteUInt32LittleEndian(unit.AsSpan(24, 4), createdTimestamp);
        return unit;
    }

    public static byte[] EncodeItemAdd(ReadOnlySpan<byte> unit)
    {
        if (unit.Length != 140) throw new ArgumentException("unit must be 140 bytes", nameof(unit));
        var packet = new byte[3 + 3 + 9 + 112];
        packet[0] = 0x71;
        packet[1] = 0xcc;
        packet[2] = 0x00;
        unit.Slice(1, 3).CopyTo(packet.AsSpan(3, 3));
        unit.Slice(12, 9).CopyTo(packet.AsSpan(6, 9));
        unit.Slice(24, 112).CopyTo(packet.AsSpan(15, 112));
        return packet;
    }

    public static Dictionary<int, int> InitialPlayerAttributes(LoadedTableRow model, LoadedTableRow career, int careerId)
    {
        ArgumentNullException.ThrowIfNull(model);
        ArgumentNullException.ThrowIfNull(career);

        var modelFields = new (int Attr, int Col)[]
        {
            (32, 3), (1, 4), (3, 5), (4, 6), (5, 7), (6, 8), (12, 9), (14, 11), (15, 12),
            (16, 13), (17, 15), (18, 16), (19, 17), (20, 18), (21, 19), (35, 20), (75, 21),
        };

        var attrs = new Dictionary<int, int>();
        foreach (var (attr, col) in modelFields)
        {
            attrs[attr] = OptInt(model.Cells[col]);
        }
        foreach (var (attr, col) in new[] { (3, 2), (4, 3), (5, 4), (6, 5) })
        {
            attrs[attr] += OptInt(career.Cells[col]);
        }
        attrs[33] = OptInt(career.Cells[16]);
        foreach (var (attr, col) in new[] { (12, 6), (14, 8), (15, 9), (16, 10) })
        {
            attrs[attr] += OptInt(career.Cells[col]);
        }

        if (careerId == 10)
        {
            int rage = OptInt(model.Cells[14]) + OptInt(career.Cells[11]);
            attrs[26] = rage;
            attrs[25] = rage;
        }
        else
        {
            attrs[13] = OptInt(model.Cells[10]) + OptInt(career.Cells[7]);
            attrs[8] = attrs[33] == 2 ? 0 : 10 * attrs[5] + attrs[13];
        }

        attrs[7] = 10 * attrs[4] + attrs[12];
        attrs[10] = attrs[6] / 2 + attrs[15];
        attrs[52] = 1;
        attrs[54] = 0;
        attrs[55] = 0;
        return attrs;
    }

    public static int[] ConfiguredItemIds(LoadedTable table, LoadedTableRow row, int column)
    {
        if (column >= table.ColumnTypes.Count)
        {
            return [];
        }
        if (table.ColumnTypes[column] != 4)
        {
            throw new InvalidDataException($"table {table.Registration.TableId} column {column} is not an integer array");
        }
        string raw = column < row.Cells.Length ? row.Cells[column].Trim() : "";
        if (raw.Length == 0)
        {
            return [];
        }
        var parts = raw.Split('*');
        var ids = new int[parts.Length];
        for (int i = 0; i < parts.Length; i++)
        {
            int itemId = TableReader.ParseInt(parts[i]);
            if (itemId <= 0)
            {
                throw new InvalidDataException($"invalid starter item at {row.Path}:{row.Line}, column {column}");
            }
            ids[i] = itemId;
        }
        return ids;
    }

    public static (int Slot, int Kind, int Action)[] ConfiguredShortcuts(LoadedTableRow career)
    {
        string raw = career.Cells[14].Trim();
        if (raw.Length == 0)
        {
            return [];
        }
        var values = raw.Split('*').Select(TableReader.ParseInt).ToArray();
        if (values.Length % 3 != 0)
        {
            throw new InvalidDataException($"incomplete shortcut configuration at {career.Path}:{career.Line}");
        }
        var result = new (int, int, int)[values.Length / 3];
        for (int i = 0; i < result.Length; i++)
        {
            result[i] = (values[i * 3], values[i * 3 + 1], values[i * 3 + 2]);
        }
        return result;
    }

    public static StarterInventoryPlan BuildPlan(TableSet tables, int modelId, int careerId, int? weapon = null)
    {
        ArgumentNullException.ThrowIfNull(tables);
        var config = tables.Manager;
        var models = config.Table(ModelTable);
        var careers = config.Table(CareerTable);
        var boxes = config.Table(BoxTable);
        var itemTemplates = config.Table(ItemTable);

        var model = models.Row(modelId);
        var career = careers.Row(careerId);
        var limits = new Dictionary<int, int>(10);
        for (int box = 1; box <= 10; box++)
        {
            limits[box] = TableReader.ParseInt(boxes.Row(box).Cells[3]);
        }
        var initialLimits = new Dictionary<int, int>(limits);
        if (limits[1] < 0 || limits[1] > Server.InventoryRuntime.PositionStride)
        {
            throw new InvalidDataException("invalid initial backpack size");
        }

        var grants = new List<StarterGrant>();
        var occupied = new HashSet<int>();
        var sources = new[]
        {
            ConfiguredItemIds(careers, career, 12),
            ConfiguredItemIds(models, model, 24),
        };

        foreach (var itemIds in sources)
        {
            foreach (int rawTemplateId in itemIds)
            {
                int templateId = rawTemplateId;
                var template = itemTemplates.Row(templateId);
                int category = TableReader.ParseInt(template.Cells[2]);
                if (category == 100 && weapon.HasValue)
                {
                    templateId = weapon.Value;
                    template = itemTemplates.Row(templateId);
                    if (TableReader.ParseInt(template.Cells[2]) != category)
                    {
                        throw new InvalidDataException("expected a weapon for the practice loadout");
                    }
                }

                int durability = OptInt(template.Cells[18]);
                int binding = OptInt(template.Cells[42]);
                string timer = template.Cells[40].Trim();
                if (timer.Length > 0 && TableReader.ParseInt(timer) < 0)
                {
                    throw new InvalidDataException($"fixed calendar item expiry is unsupported for starter item {templateId}");
                }

                int? bagPosition = null;
                for (int cell = 0; cell < limits[1]; cell++)
                {
                    int candidate = Server.InventoryRuntime.PositionStride + cell;
                    if (!occupied.Contains(candidate))
                    {
                        bagPosition = candidate;
                        break;
                    }
                }
                if (bagPosition == null)
                {
                    throw new InvalidDataException("starter items exceed the initial backpack capacity");
                }

                int position = EquipmentSlots.TryGetValue(category, out int eqSlot) ? eqSlot : bagPosition.Value;
                int? expandedBox = null;
                if (category == BagEquipmentCategory)
                {
                    int capacity = 6 * TableReader.ParseInt(template.Cells[7]);
                    if (capacity <= 0 || capacity > Server.InventoryRuntime.PositionStride)
                    {
                        throw new InvalidDataException($"unsupported bag capacity for item {templateId}");
                    }
                    int? freePack = null;
                    for (int p = 0; p < PackSlots.Length; p++)
                    {
                        int box = 4 + p;
                        if (limits[box] <= capacity && !occupied.Contains(PackSlots[p]))
                        {
                            freePack = PackSlots[p];
                            expandedBox = box;
                            break;
                        }
                    }
                    if (freePack == null)
                    {
                        throw new InvalidDataException($"unsupported starter bag placement for item {templateId}");
                    }
                    position = freePack.Value;
                    limits[expandedBox!.Value] = capacity;
                }
                else if (position == bagPosition.Value &&
                         ((category >= 100 && category <= 401) || (category >= 7100 && category < 7300)))
                {
                    throw new InvalidDataException($"unresolved starter equipment category {category} for item {templateId}");
                }

                if (!occupied.Add(position))
                {
                    throw new InvalidDataException($"starter equipment slot collision at {position}");
                }

                grants.Add(new StarterGrant(
                    templateId,
                    template.Cells[1],
                    1,
                    bagPosition.Value,
                    position,
                    durability,
                    durability,
                    binding == 2,
                    !string.IsNullOrWhiteSpace(template.Cells[39]) || timer.Length > 0,
                    expandedBox));
            }
        }

        var attributes = InitialPlayerAttributes(model, career, careerId);
        return new StarterInventoryPlan(
            modelId,
            careerId,
            attributes[1],
            attributes,
            ConfiguredItemIds(careers, career, 13),
            ConfiguredShortcuts(career),
            initialLimits,
            limits,
            grants.ToArray());
    }

    private static int OptInt(string raw) =>
        string.IsNullOrWhiteSpace(raw) ? 0 : TableReader.ParseInt(raw);
}
