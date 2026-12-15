using System.Globalization;
using XunXian.Resources.Tables;

namespace XunXian.Scripting.Vm;

public sealed class ScriptString
{
    public string Value { get; set; }

    public ScriptString(object? value = null)
    {
        Value = value switch
        {
            null => "",
            ScriptString s => s.Value,
            _ => Convert.ToString(value, CultureInfo.InvariantCulture) ?? ""
        };
    }

    public ScriptString Assign(object? value)
    {
        Value = value switch
        {
            null => "",
            ScriptString s => s.Value,
            _ => Convert.ToString(value, CultureInfo.InvariantCulture) ?? ""
        };
        return this;
    }

    public ScriptString Append(object? value)
    {
        Value += value switch
        {
            null => "",
            ScriptString s => s.Value,
            _ => Convert.ToString(value, CultureInfo.InvariantCulture) ?? ""
        };
        return this;
    }

    public string CStr() => Value;
    public int GetLength() => Value.Length;
    public bool IsEmpty() => Value.Length == 0;
    public void Empty() => Value = "";
    public override string ToString() => Value;
}

public sealed class ScriptVariant
{
    public object? Scalar { get; set; }
    public Dictionary<object, ScriptVariant> Entries { get; } = [];

    public ScriptVariant(object? scalar = null)
    {
        Scalar = scalar;
    }

    public ScriptVariant Ref(object key)
    {
        if (!Entries.TryGetValue(key, out var existing))
        {
            existing = new ScriptVariant(0L);
            Entries[key] = existing;
        }
        return existing;
    }

    public bool Has(object key) => Entries.ContainsKey(key);

    public ScriptVariant Get(object key) =>
        Entries.TryGetValue(key, out var existing) ? existing : new ScriptVariant(0L);

    public void PushBack(object? value) => Set(Entries.Count, value);

    public void Set(object key, object? value)
    {
        if (value is ScriptVariant other)
        {
            var clone = new ScriptVariant(other.Scalar);
            foreach (var kv in other.Entries) clone.Entries[kv.Key] = kv.Value;
            Entries[key] = clone;
        }
        else
        {
            Entries[key] = new ScriptVariant(value);
        }
    }

    public long ToInt() => Scalar switch
    {
        bool b => b ? 1L : 0L,
        int i => i,
        long l => l,
        double d => (long)d,
        float f => (long)f,
        string s when long.TryParse(s, NumberStyles.Integer, CultureInfo.InvariantCulture, out long v) => v,
        _ => 0L
    };

    public string ToStr() => Scalar == null ? "" : Convert.ToString(Scalar, CultureInfo.InvariantCulture) ?? "";
}

public sealed class ExcelLineProxy(LoadedTableRow row)
{
    public string SafeGetStr(int col) =>
        col >= 0 && col < row.Cells.Length ? row.Cells[col].Trim() : "";

    public int SafeGetInt(int col)
    {
        if (col < 0 || col >= row.Cells.Length) return 0;
        var raw = row.Cells[col].Trim();
        return raw.Length == 0 ? 0 : TableReader.ParseInt(raw);
    }

    public int GetArraySize(int col) => ArrayTokens(col).Length;

    public int SafeGetArrayInt(int col, int index)
    {
        var tokens = ArrayTokens(col);
        return index >= 0 && index < tokens.Length ? tokens[index] : 0;
    }

    private int[] ArrayTokens(int col)
    {
        if (col < 0 || col >= row.Cells.Length) return [];
        var raw = row.Cells[col].Trim();
        if (raw.Length == 0) return [];
        return raw.Split('*', StringSplitOptions.RemoveEmptyEntries)
            .Select(TableReader.ParseInt)
            .ToArray();
    }
}

public sealed class UtilityData
{
    private readonly List<object?> items = [];
    public void Add(object? value) => items.Add(value);
    public int Count => items.Count;
    public object? Get(int index) => index >= 0 && index < items.Count ? items[index] : 0L;
    public void Clear() => items.Clear();
}

public sealed record AreaPos(double X, double Y, double Z);

public sealed class ScriptSceneState
{
    public Dictionary<int, long> TempState { get; } = [];
    public ScriptVariant Variant { get; } = new();
    public List<int>? PlayerGids { get; init; }
}

public sealed class ScriptPlayerState
{
    public Dictionary<int, long> DwordTemp { get; } = [];
    public Dictionary<int, long> Attributes { get; } = [];
    public HashSet<int> States { get; } = [];
    public Dictionary<int, long> BitFlags { get; } = [];
}

public sealed class WorldScriptHost : IScriptHost
{
    public static readonly IReadOnlyDictionary<string, object?> DefaultBuiltinConstants =
        new Dictionary<string, object?>(StringComparer.Ordinal)
        {
            ["define"] = 23L,
            ["PlayerAtb_BoundMoney"] = 62L,
            ["NULL"] = null,
            ["null"] = null,
            ["true"] = true,
            ["false"] = false,
        };

    public TableManager? Tables { get; }
    public TableManager? DynamicTables { get; }
    public Dictionary<int, ScriptSceneState> Scenes { get; } = [];
    public Dictionary<int, ScriptPlayerState> Players { get; } = [];
    public int ServerIndex { get; set; }
    public string CurrentScriptKey { get; set; }
    public int CurrentScriptId { get; set; }
    public int CurrentTime { get; set; }
    public int TickCount { get; set; }
    public Dictionary<string, object?> Constants { get; }

    public List<(string Name, object?[] Args)> UnboundCalls { get; } = [];
    public List<(string Module, string Function, int DelaySteps, object?[] Args)> Timers { get; } = [];
    public List<string> PrintfLogs { get; } = [];
    public List<(string Message, long[] Values)> ErrorLogs { get; } = [];
    public List<(int PlayerGid, int SceneExcelId)> SceneChanges { get; } = [];
    public List<(int SceneId, int Slot, long Value)> TempWrites { get; } = [];
    public List<(int PlayerGid, int Slot, long Value)> PlayerTempWrites { get; } = [];
    public List<(int PlayerGid, int GroupId, int SrcOnlyId, int Duration)> StateAdditions { get; } = [];

    public WorldScriptHost(
        TableManager? tables = null,
        TableManager? dynamicTables = null,
        int serverIndex = 1,
        string currentScriptKey = "",
        int currentScriptId = 0,
        int currentTime = 0,
        int tickCount = 0)
    {
        Tables = tables;
        DynamicTables = dynamicTables;
        ServerIndex = serverIndex;
        CurrentScriptKey = currentScriptKey;
        CurrentScriptId = currentScriptId;
        CurrentTime = currentTime;
        TickCount = tickCount;
        Constants = new Dictionary<string, object?>(DefaultBuiltinConstants, StringComparer.Ordinal);
    }

    public ScriptSceneState EnsureScene(int sceneId)
    {
        if (!Scenes.TryGetValue(sceneId, out var state))
        {
            state = new ScriptSceneState();
            Scenes[sceneId] = state;
        }
        return state;
    }

    public ScriptPlayerState EnsurePlayer(int playerGid)
    {
        if (!Players.TryGetValue(playerGid, out var state))
        {
            state = new ScriptPlayerState();
            Players[playerGid] = state;
        }
        return state;
    }

    public ExcelLineProxy? GetExcelLine(int tableId, int rowKey) => LookupRow(Tables, tableId, rowKey);
    public ExcelLineProxy? GetDynamicLine(int tableId, int rowKey) => LookupRow(DynamicTables, tableId, rowKey);

    private static ExcelLineProxy? LookupRow(TableManager? manager, int tableId, int rowKey)
    {
        if (manager == null) return null;
        try
        {
            return new ExcelLineProxy(manager.Table(tableId).Row(rowKey));
        }
        catch (Exception ex) when (ex is MissingTableException or MissingRowException or AmbiguousRowException)
        {
            return null;
        }
    }

    public ScriptCallResult Invoke(string functionName, ReadOnlySpan<long> arguments)
    {
        var boxed = new object?[arguments.Length];
        for (int i = 0; i < arguments.Length; i++) boxed[i] = arguments[i];
        if (TryInvokeGlobal(functionName, boxed, out var result))
        {
            return new ScriptCallResult(true, ScriptValueHelper.ToLong(result));
        }
        return new ScriptCallResult(false, 0);
    }

    public bool TryInvokeGlobal(string name, object?[] args, out object? result)
    {
        switch (name)
        {
            case "G_GetExcelLine":
                result = args.Length >= 2 ? GetExcelLine(ArgInt(args, 0), ArgInt(args, 1)) : null;
                return true;
            case "G_GetDynamicLine":
                result = args.Length >= 2 ? GetDynamicLine(ArgInt(args, 0), ArgInt(args, 1)) : null;
                return true;
            case "G_GetDefineStr":
                result = GetExcelLine(23, ArgInt(args, 0))?.SafeGetStr(1) ?? "";
                return true;
            case "G_GetDynamicDefineInt":
                result = (long)(GetDynamicLine(22, ArgInt(args, 0))?.SafeGetInt(1) ?? 0);
                return true;
            case "G_GetDist":
                result = args.Length >= 4
                    ? double.Hypot(ArgDouble(args, 0) - ArgDouble(args, 2), ArgDouble(args, 1) - ArgDouble(args, 3))
                    : 0.0;
                return true;
            case "G_GetServerIndex":
                result = (long)ServerIndex;
                return true;
            case "G_GetCurrentTime":
                result = (long)CurrentTime;
                return true;
            case "G_GetTickCount":
                result = (long)TickCount;
                return true;
            case "G_IntToInt64":
                result = ArgLong(args, 0);
                return true;
            case "G_IsInt64EqualInt64":
                result = ArgLong(args, 0) == ArgLong(args, 1);
                return true;
            case "G_Rand":
                result = 0L;
                return true;
            case "G_GetPlayer":
                result = Players.TryGetValue(ArgInt(args, 0), out var pd) ? new PlayerChaProxy(this, ArgInt(args, 0), pd) : null;
                return true;
            case "G_GetScn":
                result = Scenes.TryGetValue(ArgInt(args, 0), out var sd) ? new ScnUnitProxy(this, ArgInt(args, 0), sd) : null;
                return true;
            case "G_ChgScn":
                SceneChanges.Add((ArgInt(args, 0), ArgInt(args, 1)));
                result = true;
                return true;
            case "G_AddTimerFunc1":
            case "G_AddTimerFunc2":
            case "G_AddTimerFunc3":
            case "G_AddTimerFunc4":
                Timers.Add((args.Length > 0 && args[0] != null ? args[0]!.ToString()! : CurrentScriptKey,
                    args.Length > 1 ? args[1]?.ToString() ?? "" : "",
                    ArgInt(args, 2),
                    args.Length > 3 ? args[3..] : []));
                result = 0L;
                return true;
            case "G_Printf":
                PrintfLogs.Add(args.Length > 0 ? args[0]?.ToString() ?? "" : "");
                result = 0L;
                return true;
            case "G_OutputError":
                ErrorLogs.Add((args.Length > 0 ? args[0]?.ToString() ?? "" : "", []));
                result = 0L;
                return true;
            case "G_OutputErrorInt1":
                ErrorLogs.Add((args.Length > 0 ? args[0]?.ToString() ?? "" : "", [ArgLong(args, 1)]));
                result = 0L;
                return true;
            case "G_OutputErrorInt2":
                ErrorLogs.Add((args.Length > 0 ? args[0]?.ToString() ?? "" : "", [ArgLong(args, 1), ArgLong(args, 2)]));
                result = 0L;
                return true;
            case "string":
                result = new ScriptString(args.Length > 0 ? args[0] : "");
                return true;
            case "G_Itoa":
                result = ArgLong(args, 0).ToString(CultureInfo.InvariantCulture);
                return true;
            case "G_Strcmp":
                result = (long)string.CompareOrdinal(
                    args.Length > 0 ? args[0]?.ToString() ?? "" : "",
                    args.Length > 1 ? args[1]?.ToString() ?? "" : "");
                return true;
            default:
                UnboundCalls.Add((name, args));
                result = 0L;
                return false;
        }
    }

    public object? InvokeMember(object? target, string member, object?[] args)
    {
        switch (target)
        {
            case null:
                return 0L;
            case ScriptString s:
                return member switch
                {
                    "c_str" => s.CStr(),
                    "GetLength" => (long)s.GetLength(),
                    "IsEmpty" => s.IsEmpty(),
                    "Empty" => InvokeAction(() => s.Empty()),
                    "assign" => s.Assign(args.Length > 0 ? args[0] : ""),
                    "append" => s.Append(args.Length > 0 ? args[0] : ""),
                    _ => RecordUnbound($"ScriptString.{member}", args)
                };
            case ScriptVariant v:
                return member switch
                {
                    "ref" => v.Ref(args.Length > 0 && args[0] != null ? args[0]! : 0L),
                    "has" => v.Has(args.Length > 0 && args[0] != null ? args[0]! : 0L),
                    "get" => v.Get(args.Length > 0 && args[0] != null ? args[0]! : 0L),
                    "set" => InvokeAction(() => v.Set(args[0]!, args.Length > 1 ? args[1] : 0L)),
                    "push_back" => InvokeAction(() => v.PushBack(args.Length > 0 ? args[0] : 0L)),
                    "to_int" => v.ToInt(),
                    "to_str" => v.ToStr(),
                    _ => RecordUnbound($"ScriptVariant.{member}", args)
                };
            case ExcelLineProxy row:
                return member switch
                {
                    "SafeGetStr" => row.SafeGetStr(ArgInt(args, 0)),
                    "SafeGetInt" => (long)row.SafeGetInt(ArgInt(args, 0)),
                    "GetArraySize" => (long)row.GetArraySize(ArgInt(args, 0)),
                    "SafeGetArrayInt" => (long)row.SafeGetArrayInt(ArgInt(args, 0), ArgInt(args, 1)),
                    _ => RecordUnbound($"ExcelLine.{member}", args)
                };
            case ScnUnitProxy scn:
                return scn.Invoke(member, args);
            case PlayerChaProxy cha:
                return cha.Invoke(member, args);
            case PlayerMngProxy pm:
                return pm.Invoke(member, args);
            case StateMngProxy sm:
                return sm.Invoke(member, args);
            case UtilityData ud:
                return member switch
                {
                    "Add" => InvokeAction(() => ud.Add(args.Length > 0 ? args[0] : null)),
                    "GetCount" => (long)ud.Count,
                    "Get" => ud.Get(ArgInt(args, 0)),
                    "Clear" => InvokeAction(() => ud.Clear()),
                    _ => RecordUnbound($"UtilityData.{member}", args)
                };
            default:
                return RecordUnbound($"{target.GetType().Name}.{member}", args);
        }
    }

    internal object? RecordUnbound(string name, object?[] args)
    {
        UnboundCalls.Add((name, args));
        return 0L;
    }

    private static object? InvokeAction(Action action) { action(); return 0L; }
    internal static int ArgInt(object?[] args, int idx) => idx < args.Length ? (int)ScriptValueHelper.ToLong(args[idx]) : 0;
    internal static long ArgLong(object?[] args, int idx) => idx < args.Length ? ScriptValueHelper.ToLong(args[idx]) : 0L;
    internal static double ArgDouble(object?[] args, int idx) => idx < args.Length ? ScriptValueHelper.ToDouble(args[idx]) : 0.0;
}

public sealed class ScnUnitProxy(WorldScriptHost host, int sceneId, ScriptSceneState state)
{
    public object? Invoke(string member, object?[] args) => member switch
    {
        "GetScnExcelID" or "GetExcelID" => (long)sceneId,
        "GetDwordTemp" => state.TempState.GetValueOrDefault(WorldScriptHost.ArgInt(args, 0), 0L),
        "SetDwordTemp" => SetTemp(WorldScriptHost.ArgInt(args, 0), WorldScriptHost.ArgLong(args, 1)),
        "GetVariant" => state.Variant,
        _ => host.RecordUnbound($"ScnUnit.{member}", args)
    };

    private long SetTemp(int slot, long value)
    {
        state.TempState[slot] = value;
        host.TempWrites.Add((sceneId, slot, value));
        return 0L;
    }
}

public sealed class PlayerChaProxy(WorldScriptHost host, int gid, ScriptPlayerState state)
{
    public object? Invoke(string member, object?[] args) => member switch
    {
        "GetGID" => (long)gid,
        "GetPlayerDataMng" => new PlayerMngProxy(host, gid, state),
        "GetStateMng" => new StateMngProxy(host, gid, state),
        _ => host.RecordUnbound($"PlayerCha.{member}", args)
    };
}

public sealed class PlayerMngProxy(WorldScriptHost host, int gid, ScriptPlayerState state)
{
    public object? Invoke(string member, object?[] args) => member switch
    {
        "GetGID" => (long)gid,
        "GetDwordTemp" => state.DwordTemp.GetValueOrDefault(WorldScriptHost.ArgInt(args, 0), 0L),
        "SetDwordTemp" => SetTemp(WorldScriptHost.ArgInt(args, 0), WorldScriptHost.ArgLong(args, 1)),
        "GetAtb" => state.Attributes.GetValueOrDefault(WorldScriptHost.ArgInt(args, 0), 0L),
        "SetAtb" => SetAtb(WorldScriptHost.ArgInt(args, 0), WorldScriptHost.ArgLong(args, 1)),
        _ => host.RecordUnbound($"PlayerMng.{member}", args)
    };

    private long SetTemp(int slot, long value)
    {
        state.DwordTemp[slot] = value;
        host.PlayerTempWrites.Add((gid, slot, value));
        return 0L;
    }

    private long SetAtb(int attr, long value)
    {
        state.Attributes[attr] = value;
        return value;
    }
}

public sealed class StateMngProxy(WorldScriptHost host, int gid, ScriptPlayerState state)
{
    public object? Invoke(string member, object?[] args) => member switch
    {
        "GetStateGroup" => state.States.Contains(WorldScriptHost.ArgInt(args, 0) & 0xFFFF) ? (long)(WorldScriptHost.ArgInt(args, 0) & 0xFFFF) : null,
        "AddStateGroup" => AddState(WorldScriptHost.ArgInt(args, 0) & 0xFFFF, WorldScriptHost.ArgInt(args, 1), WorldScriptHost.ArgInt(args, 2)),
        "DelStateGroupByGroupID" => DelState(WorldScriptHost.ArgInt(args, 0)),
        _ => host.RecordUnbound($"StateMng.{member}", args)
    };

    private bool AddState(int groupId, int srcId, int duration)
    {
        state.States.Add(groupId);
        host.StateAdditions.Add((gid, groupId, srcId, duration));
        return true;
    }

    private long DelState(int groupId)
    {
        state.States.Remove(groupId);
        return 0L;
    }
}

internal static class ScriptValueHelper
{
    public static bool IsTruthy(object? value) => value switch
    {
        null => false,
        bool b => b,
        int i => i != 0,
        long l => l != 0,
        double d => d != 0.0,
        float f => f != 0.0f,
        string s => s.Length > 0,
        ScriptString ss => ss.Value.Length > 0,
        ScriptVariant sv => sv.ToInt() != 0,
        _ => true
    };

    public static long ToLong(object? value) => value switch
    {
        null => 0L,
        bool b => b ? 1L : 0L,
        int i => i,
        long l => l,
        double d => (long)d,
        float f => (long)f,
        string s when long.TryParse(s, NumberStyles.Integer, CultureInfo.InvariantCulture, out long v) => v,
        ScriptVariant sv => sv.ToInt(),
        _ => 0L
    };

    public static double ToDouble(object? value) => value switch
    {
        null => 0.0,
        bool b => b ? 1.0 : 0.0,
        int i => i,
        long l => l,
        double d => d,
        float f => f,
        string s when double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out double v) => v,
        ScriptVariant sv => sv.ToInt(),
        _ => 0.0
    };

    public static bool IsFloating(object? value) => value is double or float;
}
