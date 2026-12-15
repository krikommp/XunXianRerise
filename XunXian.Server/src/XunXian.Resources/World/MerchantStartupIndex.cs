using XunXian.Resources.Tables;

namespace XunXian.Resources.World;

public sealed record TableRowSource(int TableId, string Path, int Line);

public sealed record MerchantTableSource(
    int TableId,
    string Status,
    IReadOnlyList<ResourceProvenance> Members,
    string[] MissingMembers);

public sealed record ProductReference(
    int Ordinal,
    int? ProductId,
    string Status,
    TableRowSource? ProductSource = null,
    int? ItemId = null,
    TableRowSource? ItemSource = null,
    int? ItemColumn37 = null);

public sealed record MerchantEntry(
    int? MerchantId,
    int? MerchantType,
    string Status,
    TableRowSource Source,
    ProductReference[] References)
{
    public ProductReference[] Candidates() =>
        References.Where(r => r.Status == "candidate").ToArray();
}

public sealed class MerchantStartupIndex
{
    public const int MerchantTable = 95;
    public const int ProductTable = 50;
    public const int ItemTable = 41;

    public static readonly IReadOnlyDictionary<int, IReadOnlyDictionary<int, int>> RequiredColumns =
        new Dictionary<int, IReadOnlyDictionary<int, int>>
        {
            [MerchantTable] = new Dictionary<int, int> { [0] = 0, [1] = 0, [2] = 4 },
            [ProductTable] = new Dictionary<int, int> { [0] = 0, [1] = 0 },
            [ItemTable] = new Dictionary<int, int> { [0] = 0, [37] = 0 },
        };

    public MerchantEntry[] Entries { get; }
    public IReadOnlyDictionary<int, MerchantEntry> ByMerchant { get; }
    public IReadOnlyDictionary<int, MerchantTableSource> Sources { get; }

    private MerchantStartupIndex(
        MerchantEntry[] entries,
        Dictionary<int, MerchantEntry> byMerchant,
        Dictionary<int, MerchantTableSource> sources)
    {
        Entries = entries;
        ByMerchant = byMerchant;
        Sources = sources;
    }

    public static MerchantStartupIndex FromTables(
        IReadOnlyDictionary<int, LoadedTable> tables,
        IReadOnlyDictionary<int, IReadOnlyList<string>>? missingMembers = null)
    {
        ArgumentNullException.ThrowIfNull(tables);
        var sources = new Dictionary<int, MerchantTableSource>();
        var available = new Dictionary<int, LoadedTable>();

        foreach (var (tableId, required) in RequiredColumns)
        {
            string[] missing = missingMembers != null && missingMembers.TryGetValue(tableId, out var m)
                ? m.ToArray()
                : [];
            if (!tables.TryGetValue(tableId, out var table))
            {
                sources[tableId] = new MerchantTableSource(tableId, "unavailable", [], missing);
                continue;
            }

            bool compatible = table.Registration.KeyColumn == 0 &&
                              required.All(kv => table.TypeCode(kv.Key) == kv.Value);
            string status = compatible ? "available" : "incompatible_schema";
            if (compatible)
            {
                available[tableId] = table;
            }
            sources[tableId] = new MerchantTableSource(tableId, status, table.Members, missing);
        }

        var ordered = new List<MerchantEntry>();
        var registered = new Dictionary<int, MerchantEntry>();

        if (available.TryGetValue(MerchantTable, out var merchantTable) &&
            available.TryGetValue(ProductTable, out _))
        {
            var direct = new Dictionary<int, bool>
            {
                [ProductTable] = IsDirectIndex(available.GetValueOrDefault(ProductTable)),
                [ItemTable] = IsDirectIndex(available.GetValueOrDefault(ItemTable)),
            };

            foreach (var row in merchantTable.Records)
            {
                var source = new TableRowSource(MerchantTable, row.Path, row.Line);
                int merchantId;
                try
                {
                    merchantId = ParseOptionalInt(Cell(row, 0));
                }
                catch (Exception ex) when (ex is FormatException or OverflowException)
                {
                    ordered.Add(new MerchantEntry(null, null, "invalid_merchant_id", source, []));
                    continue;
                }

                if (merchantId <= 0)
                {
                    ordered.Add(new MerchantEntry(merchantId, null, "nonpositive_merchant_id", source, []));
                    continue;
                }
                if (registered.ContainsKey(merchantId))
                {
                    ordered.Add(new MerchantEntry(merchantId, null, "duplicate_merchant", source, []));
                    continue;
                }

                int merchantType;
                try
                {
                    merchantType = ParseOptionalInt(Cell(row, 1));
                }
                catch (Exception ex) when (ex is FormatException or OverflowException)
                {
                    ordered.Add(new MerchantEntry(merchantId, null, "invalid_merchant_type", source, []));
                    continue;
                }

                MerchantEntry entry;
                if (merchantType == 3)
                {
                    entry = new MerchantEntry(merchantId, merchantType, "deferred_type_3", source, []);
                }
                else
                {
                    string raw = Cell(row, 2);
                    var references = string.IsNullOrWhiteSpace(raw)
                        ? []
                        : raw.Split('*')
                            .Select((token, idx) => ResolveReference(idx, token, available, sources, direct))
                            .ToArray();
                    entry = new MerchantEntry(merchantId, merchantType, "registered", source, references);
                }

                ordered.Add(entry);
                registered[merchantId] = entry;
            }
        }

        return new MerchantStartupIndex(ordered.ToArray(), registered, sources);
    }

    public MerchantEntry? Query(int merchantId) => ByMerchant.GetValueOrDefault(merchantId);

    private static ProductReference ResolveReference(
        int ordinal,
        string token,
        Dictionary<int, LoadedTable> available,
        Dictionary<int, MerchantTableSource> sources,
        Dictionary<int, bool> direct)
    {
        int productId;
        try
        {
            productId = ParseOptionalInt(token);
        }
        catch (Exception ex) when (ex is FormatException or OverflowException)
        {
            return new ProductReference(ordinal, null, "invalid_product_id");
        }

        var (product, productLookupStatus) = Lookup(
            available.GetValueOrDefault(ProductTable), sources[ProductTable], productId, "product", direct[ProductTable]);
        if (product == null)
        {
            return new ProductReference(ordinal, productId, productLookupStatus);
        }

        var productSource = new TableRowSource(ProductTable, product.Path, product.Line);
        int itemId;
        try
        {
            itemId = ParseOptionalInt(Cell(product, 1));
        }
        catch (Exception ex) when (ex is FormatException or OverflowException)
        {
            return new ProductReference(ordinal, productId, "invalid_item_id", productSource);
        }
        if (itemId == 0)
        {
            return new ProductReference(ordinal, productId, "zero_item", productSource, itemId);
        }

        var (item, itemLookupStatus) = Lookup(
            available.GetValueOrDefault(ItemTable), sources[ItemTable], itemId, "item", direct[ItemTable]);
        if (item == null)
        {
            return new ProductReference(ordinal, productId, itemLookupStatus, productSource, itemId);
        }

        var itemSource = new TableRowSource(ItemTable, item.Path, item.Line);
        int flag;
        try
        {
            flag = ParseOptionalInt(Cell(item, 37));
        }
        catch (Exception ex) when (ex is FormatException or OverflowException)
        {
            return new ProductReference(ordinal, productId, "invalid_item_flag", productSource, itemId, itemSource);
        }

        string status = flag == 1 ? "item_excluded" : "candidate";
        return new ProductReference(ordinal, productId, status, productSource, itemId, itemSource, flag);
    }

    private static (LoadedTableRow? Row, string Status) Lookup(
        LoadedTable? table,
        MerchantTableSource source,
        int key,
        string kind,
        bool directIndex)
    {
        if (table == null) return (null, $"{kind}_table_unavailable");
        if (table.AmbiguousKeys.Contains(key) && !directIndex) return (null, $"ambiguous_{kind}");
        if (table.ByKey.TryGetValue(key, out var row)) return (row, "found");
        if (source.MissingMembers.Length > 0) return (null, $"{kind}_table_incomplete");
        return (null, $"missing_{kind}");
    }

    private static bool IsDirectIndex(LoadedTable? table)
    {
        if (table == null || table.ByKey.Count == 0) return false;
        int min = int.MaxValue, max = int.MinValue;
        foreach (int k in table.ByKey.Keys)
        {
            if (k < min) min = k;
            if (k > max) max = k;
        }
        return min >= 0 && max <= 65_529;
    }

    private static int ParseOptionalInt(string raw) =>
        string.IsNullOrWhiteSpace(raw) ? 0 : TableReader.ParseInt(raw);

    private static string Cell(LoadedTableRow row, int column) =>
        column < row.Cells.Length ? row.Cells[column] : "";
}
