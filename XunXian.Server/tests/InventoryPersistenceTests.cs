using XunXian.Persistence;
using XunXian.Protocol;
using XunXian.Runtime.ControlPlane;

namespace Server;

static class InventoryPersistenceTests
{
    private const string AccountName = "inventory-persistence";
    private const ulong CharacterId = 101;
    private const ulong ItemA = 1001, ItemB = 1002, ItemC = 1003;
    private static readonly ulong Account = OfflineCharacters.AccountId(AccountName);

    private static byte[] MakeRawItem(ulong id, ushort template, ushort position, ushort quantity, byte tailMarker)
    {
        var raw = InventoryUnit.Create(template, id, position, wear: 4, maxWear: 11,
            quantity: quantity, flags: 8, created: 123).Raw.ToArray();
        raw[28] = tailMarker;
        raw[139] = (byte)(tailMarker ^ 0x5A);
        return raw;
    }

    private static byte[] SeedSave(params InventoryUnit[] items)
    {
        using var fixture = new OfflineControlPlane();
        GatewayCharacters.Seed(fixture, AccountName, CharacterId, x: 10, z: 10);
        var save = WithMoney(fixture.ReadSave(CharacterId.ToString())!, 42);
        return items.Length == 0 ? save : SavedInventory.Seed(save, items, new Dictionary<int, int> { [1] = 60 });
    }

    private static byte[] WithMoney(byte[] save, int money) =>
        SavedPlayerState.UpdateAttributes(save, new Dictionary<int, int> { [35] = money });

    private static Guid Operation(int sequence) => new(sequence, 0, 0, new byte[8]);

    private static CharacterSnapshot Seed(SqliteCharacterStore store, params InventoryUnit[] items)
    {
        store.Commit(new(CharacterId, Account, 0, Operation(1), SeedSave(items), GameTick: 0));
        return store.Read(CharacterId)!;
    }

    [Test]
    static void user_version_one_migrates_inventory_and_strips_payload()
    {
        var root = Directory.CreateTempSubdirectory("xx-inv-migration-");
        try
        {
            var path = Path.Combine(root.FullName, "characters.sqlite");
            var first = MakeRawItem(ItemA, 100, 200, 5, 0xAB);
            var second = MakeRawItem(ItemB, 101, 201, 6, 0xCD);
            var legacy = SavedInventory.Seed(SeedSave(), [new InventoryUnit(first), new InventoryUnit(second)],
                new Dictionary<int, int> { [1] = 24, [2] = 16 });

            using (var db = new SqliteDatabase(path))
            {
                db.Execute("""
                    PRAGMA user_version = 1;
                    CREATE TABLE character_state (
                        id TEXT PRIMARY KEY, account TEXT NOT NULL, slot INTEGER NOT NULL CHECK(slot BETWEEN 0 AND 4),
                        revision INTEGER NOT NULL CHECK(revision > 0), scene INTEGER, line INTEGER,
                        x INTEGER, y INTEGER, z INTEGER, home INTEGER, guild TEXT, tick INTEGER NOT NULL,
                        format INTEGER NOT NULL CHECK(format = 11), payload BLOB NOT NULL,
                        UNIQUE(account, slot)
                    );
                    CREATE TABLE operation_receipt (
                        id TEXT NOT NULL REFERENCES character_state(id), operation TEXT NOT NULL,
                        revision INTEGER NOT NULL, digest BLOB NOT NULL, PRIMARY KEY(id, operation)
                    );
                    CREATE TABLE game_clock (
                        singleton INTEGER PRIMARY KEY CHECK (singleton = 1), tick INTEGER NOT NULL CHECK(tick >= 0)
                    );
                    CREATE TABLE character_buff (
                        id TEXT NOT NULL REFERENCES character_state(id), serial INTEGER NOT NULL, group_id INTEGER NOT NULL,
                        expires INTEGER NOT NULL, next_pulse INTEGER, interval_seconds INTEGER NOT NULL, amount INTEGER NOT NULL,
                        PRIMARY KEY(id, serial)
                    );
                    CREATE TABLE character_cooldown (
                        id TEXT NOT NULL REFERENCES character_state(id), group_id INTEGER NOT NULL, ready INTEGER NOT NULL,
                        PRIMARY KEY(id, group_id)
                    );
                    CREATE TABLE character_quest_flag (
                        id TEXT NOT NULL REFERENCES character_state(id),
                        quest_id INTEGER NOT NULL CHECK(quest_id BETWEEN 0 AND 12799),
                        status INTEGER NOT NULL CHECK(status BETWEEN 1 AND 3),
                        PRIMARY KEY(id, quest_id)
                    );
                    CREATE TABLE character_quest_active (
                        id TEXT NOT NULL REFERENCES character_state(id),
                        quest_id INTEGER NOT NULL CHECK(quest_id BETWEEN 1 AND 12799),
                        only_id TEXT NOT NULL,
                        flags INTEGER NOT NULL CHECK(flags BETWEEN 0 AND 255),
                        timeout INTEGER NOT NULL CHECK(timeout BETWEEN 0 AND 255),
                        progress_0 INTEGER NOT NULL CHECK(progress_0 BETWEEN 0 AND 65535),
                        progress_1 INTEGER NOT NULL CHECK(progress_1 BETWEEN 0 AND 65535),
                        progress_2 INTEGER NOT NULL CHECK(progress_2 BETWEEN 0 AND 65535),
                        progress_3 INTEGER NOT NULL CHECK(progress_3 BETWEEN 0 AND 65535),
                        PRIMARY KEY(id, quest_id),
                        UNIQUE(id, only_id)
                    );
                    """);
                using var insert = db.Prepare("""
                    INSERT INTO character_state (id, account, slot, revision, tick, format, payload)
                    VALUES (?1, ?2, 0, 1, 0, 11, ?3)
                    """);
                insert.Bind(1, CharacterId.ToString());
                insert.Bind(2, Account.ToString());
                insert.Bind(3, legacy);
                Check.True(!insert.Step());
            }

            using var store = new SqliteCharacterStore(path);
            var snapshot = store.Read(CharacterId)!;
            Check.True(!SaveDocument.Parse(snapshot.Save).HasAnyProperty(74, 17));
            Check.Equal((int?)42, snapshot.Profile!.Money);
            var inventory = snapshot.Inventory!;
            Check.Equal(2, inventory.Items.Count);
            Check.True(inventory.Items[ItemA].Raw.AsSpan(28).SequenceEqual(first.AsSpan(28)));
            Check.True(inventory.Items[ItemB].Raw.AsSpan(28).SequenceEqual(second.AsSpan(28)));
            Check.Equal(2, inventory.Capacities.Count);
            Check.Equal(24, inventory.Capacities[1]);
            Check.Equal(16, inventory.Capacities[2]);

            var (units, capacities) = SavedInventory.Read(store.ExportV11(CharacterId)!);
            Check.Equal(2, units.Count);
            Check.True(units[ItemA].Raw.SequenceEqual(first));
            Check.True(units[ItemB].Raw.SequenceEqual(second));
            Check.Equal(2, capacities.Count);
            Check.Equal(24, capacities[1]);
            Check.Equal(16, capacities[2]);

            using var migrated = new SqliteDatabase(path);
            using var version = migrated.Prepare("PRAGMA user_version");
            Check.True(version.Step());
            Check.Equal(5L, version.Integer(0));
            using var payload = migrated.Prepare("SELECT payload FROM character_state WHERE id = ?1");
            payload.Bind(1, CharacterId.ToString());
            Check.True(payload.Step());
            Check.True(payload.Blob(0).SequenceEqual(snapshot.Save));
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void swap_two_items_positions_succeeds_under_unique_constraint()
    {
        var root = Directory.CreateTempSubdirectory("xx-inv-swap-");
        try
        {
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            var initial = Seed(store, new InventoryUnit(MakeRawItem(ItemA, 100, 256, 5, 0xAB)),
                new InventoryUnit(MakeRawItem(ItemB, 101, 257, 6, 0xCD)),
                new InventoryUnit(MakeRawItem(ItemC, 102, 258, 1, 0xEF)));

            CharacterSnapshot Reposition(CharacterSnapshot snapshot, int sequence,
                ushort first, ushort second, ushort third)
            {
                var inventory = snapshot.Inventory!;
                var next = inventory with
                {
                    Items = new Dictionary<ulong, SavedItemRow>
                    {
                        [ItemA] = inventory.Items[ItemA] with { Position = first },
                        [ItemB] = inventory.Items[ItemB] with { Position = second },
                        [ItemC] = inventory.Items[ItemC] with { Position = third },
                    },
                };
                store.Commit(new(CharacterId, Account, snapshot.Revision, Operation(sequence), snapshot.Save, Inventory: next));
                var persisted = store.Read(CharacterId)!;
                var rows = persisted.Inventory!.Items;
                var units = SavedInventory.Read(store.ExportV11(CharacterId)!).Units;
                Check.Equal(3, rows.Count);
                Check.Equal(3, units.Count);
                foreach (var (id, row) in next.Items)
                {
                    Check.Equal(row.Position, rows[id].Position);
                    Check.Equal(row.Position, units[id].Position);
                }
                return persisted;
            }

            var swapped = Reposition(initial, 2, 257, 256, 258);
            Reposition(swapped, 3, 258, 257, 256);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void opaque_tail_preserved_and_structured_columns_override_stale_raw_on_export()
    {
        var root = Directory.CreateTempSubdirectory("xx-inv-tail-");
        try
        {
            var path = Path.Combine(root.FullName, "characters.sqlite");
            var raw = MakeRawItem(ItemA, 100, 256, 5, 0x7E);
            using (var store = new SqliteCharacterStore(path))
                Seed(store, new InventoryUnit(raw));

            using (var db = new SqliteDatabase(path))
            {
                using var update = db.Prepare("UPDATE character_item SET quantity = 9 WHERE id = ?1");
                update.Bind(1, CharacterId.ToString());
                Check.True(!update.Step());
                using var row = db.Prepare("SELECT quantity, raw FROM character_item WHERE id = ?1");
                row.Bind(1, CharacterId.ToString());
                Check.True(row.Step());
                Check.Equal(9L, row.Integer(0));
                Check.Equal((ushort)5, new InventoryUnit(row.Blob(1)).Quantity);
            }

            using var reopened = new SqliteCharacterStore(path);
            var item = SavedInventory.Read(reopened.ExportV11(CharacterId)!).Units[ItemA];
            Check.Equal((ushort)9, item.Quantity);
            Check.Equal((byte)0x7E, item.Raw[28]);
            Check.Equal((byte)(0x7E ^ 0x5A), item.Raw[139]);
            Check.True(item.Raw[28..].SequenceEqual(raw.AsSpan(28)));
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void inventory_commit_rollback_and_receipt_replay_conflict()
    {
        var root = Directory.CreateTempSubdirectory("xx-inv-rollback-");
        try
        {
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            var initial = Seed(store, new InventoryUnit(MakeRawItem(ItemA, 100, 256, 5, 0xAB)));
            var inventory = initial.Inventory!;
            var moved = inventory with
            {
                Items = new Dictionary<ulong, SavedItemRow> { [ItemA] = inventory.Items[ItemA] with { Position = 258 } },
            };
            var write = new CharacterWrite(CharacterId, Account, initial.Revision, Operation(2),
                WithMoney(SqliteCharacterStore.MaterializeV11(initial), 555), Inventory: moved);

            try
            {
                store.Commit(write, () => throw new IOException("boom"));
                throw new Exception("Expected the commit callback to abort the write");
            }
            catch (IOException error) when (error.Message == "boom") { }

            var rolledBack = store.Read(CharacterId)!;
            Check.Equal(initial.Revision, rolledBack.Revision);
            Check.Equal((ushort)256, rolledBack.Inventory!.Items[ItemA].Position);
            Check.Equal((int?)42, rolledBack.Profile!.Money);

            Check.Equal(new CharacterReceipt(initial.Revision + 1, false), store.Commit(write));
            Check.Equal(new CharacterReceipt(initial.Revision + 1, true), store.Commit(write));
            try
            {
                store.Commit(write with { Inventory = CharacterInventory.Empty });
                throw new Exception("Expected a receipt conflict when only the inventory changes");
            }
            catch (CharacterConflictException) { }

            var persisted = store.Read(CharacterId)!;
            Check.Equal(initial.Revision + 1, persisted.Revision);
            Check.Equal((ushort)258, persisted.Inventory!.Items[ItemA].Position);
            Check.Equal((int?)555, persisted.Profile!.Money);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void update_character_without_inventory_preserves_existing_items()
    {
        var root = Directory.CreateTempSubdirectory("xx-inv-preserve-");
        try
        {
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            Seed(store, new InventoryUnit(MakeRawItem(ItemA, 100, 256, 5, 0xAB)));
            using var plane = new OfflineControlPlane(database: store);

            var snapshot = plane.ReadCharacter(Account, CharacterId)!;
            plane.UpdateCharacter(snapshot, WithMoney(plane.Materialize(snapshot), 888));

            var persisted = store.Read(CharacterId)!;
            Check.Equal((ushort)256, persisted.Inventory!.Items[ItemA].Position);
            Check.Equal((int?)888, persisted.Profile!.Money);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void duplicate_item_position_is_rejected()
    {
        var root = Directory.CreateTempSubdirectory("xx-inv-duplicate-");
        try
        {
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            var initial = Seed(store, new InventoryUnit(MakeRawItem(ItemA, 100, 256, 5, 0xAB)));
            var inventory = initial.Inventory!;
            var duplicate = inventory with
            {
                Items = new Dictionary<ulong, SavedItemRow>
                {
                    [ItemA] = inventory.Items[ItemA],
                    [ItemB] = InventorySaveCodec.FromRaw(MakeRawItem(ItemB, 101, 256, 6, 0xCD)),
                },
            };
            try
            {
                store.Commit(new(CharacterId, Account, initial.Revision, Operation(2), initial.Save, Inventory: duplicate));
                throw new Exception("Expected duplicate item positions to be rejected");
            }
            catch (Exception error) when (error is InvalidDataException or IOException) { }

            var persisted = store.Read(CharacterId)!;
            Check.Equal(initial.Revision, persisted.Revision);
            Check.Equal(ItemA, persisted.Inventory!.Items.Keys.Single());
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void export_v11_compacts_bloated_inventory_move_deltas()
    {
        var root = Directory.CreateTempSubdirectory("xx-inv-compact-");
        try
        {
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            var raw = MakeRawItem(ItemA, 100, 256, 5, 0xAB);
            var initial = Seed(store, new InventoryUnit(raw));
            var bloated = store.ExportV11(CharacterId)!;
            ushort position = 256;
            for (int moveIndex = 0; moveIndex < 20; moveIndex++)
            {
                ushort next = position == 256 ? (ushort)257 : (ushort)256;
                bloated = SavedInventory.Move(bloated, position, next, 0, _ => 99)!.Blob;
                position = next;
            }

            store.Commit(new(CharacterId, Account, initial.Revision, Operation(2), bloated));
            var persisted = store.Read(CharacterId)!;
            Check.True(!SaveDocument.Parse(persisted.Save).HasAnyProperty(74, 17));
            var exported = store.ExportV11(CharacterId)!;
            Check.True(exported.Length < bloated.Length);
            var (units, capacities) = SavedInventory.Read(exported);
            Check.Equal(1, units.Count);
            Check.Equal(60, capacities[1]);
            Check.Equal(position, units[ItemA].Position);
            Check.True(units[ItemA].Raw[28..].SequenceEqual(raw.AsSpan(28)));
        }
        finally { root.Delete(true); }
    }
}
