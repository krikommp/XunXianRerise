using XunXian.Scripting.Compiler;

namespace XunXian.Scripting.Vm;

public sealed class PixelScriptVm
{
    private sealed class ReturnSignal(object? value) : Exception
    {
        public object? Value { get; } = value;
    }

    private sealed class BreakSignal : Exception;
    private sealed class ContinueSignal : Exception;

    private sealed class Scope
    {
        private readonly Dictionary<string, object?> vars = new(StringComparer.Ordinal);
        private readonly Scope? parent;

        public Scope(Scope? parent = null) => this.parent = parent;

        public void Define(string name, object? value) => vars[name] = value;

        public bool TryGet(string name, out object? value)
        {
            if (vars.TryGetValue(name, out value)) return true;
            if (parent != null) return parent.TryGet(name, out value);
            value = null;
            return false;
        }

        public bool TrySet(string name, object? value)
        {
            if (vars.ContainsKey(name))
            {
                vars[name] = value;
                return true;
            }
            if (parent != null) return parent.TrySet(name, value);
            return false;
        }
    }

    private readonly PixelProgram program;
    private readonly WorldScriptHost host;
    private readonly int maxSteps;
    private int steps;
    private readonly Dictionary<string, Dictionary<string, long>> enumScopes = new(StringComparer.Ordinal);
    private readonly Scope globalScope = new();

    public PixelScriptVm(PixelProgram program, WorldScriptHost? host = null, int maxSteps = 100_000)
    {
        this.program = program ?? throw new ArgumentNullException(nameof(program));
        this.host = host ?? new WorldScriptHost();
        this.maxSteps = maxSteps;

        foreach (var kv in this.host.Constants)
        {
            globalScope.Define(kv.Key, kv.Value);
        }
        InitGlobals();
    }

    public static object? Execute(
        PixelProgram program,
        string functionName,
        object?[]? args = null,
        WorldScriptHost? host = null,
        int maxSteps = 100_000)
    {
        var vm = new PixelScriptVm(program, host, maxSteps);
        return vm.Call(functionName, args ?? []);
    }

    public object? Call(string functionName, params object?[] args)
    {
        if (!program.Functions.TryGetValue(functionName, out var fn))
        {
            throw new PixelScriptException($"undefined script function '{functionName}'");
        }

        var scope = new Scope(globalScope);
        for (int i = 0; i < fn.Params.Length; i++)
        {
            var p = fn.Params[i];
            if (!string.IsNullOrEmpty(p.Name))
            {
                scope.Define(p.Name, i < args.Length ? args[i] : 0L);
            }
        }

        try
        {
            ExecStatements(fn.Body, scope);
            return 0L;
        }
        catch (ReturnSignal ret)
        {
            return ret.Value;
        }
    }

    private void InitGlobals()
    {
        foreach (var enumDef in program.Enums)
        {
            long nextVal = 0;
            Dictionary<string, long>? namedScope = null;
            if (!string.IsNullOrEmpty(enumDef.Name))
            {
                namedScope = new Dictionary<string, long>(StringComparer.Ordinal);
                enumScopes[enumDef.Name] = namedScope;
            }
            foreach (var (name, valExpr) in enumDef.Entries)
            {
                long val = valExpr != null ? ScriptValueHelper.ToLong(Eval(valExpr, globalScope)) : nextVal;
                globalScope.Define(name, val);
                if (namedScope != null) namedScope[name] = val;
                nextVal = val + 1;
            }
        }

        foreach (var decl in program.Globals)
        {
            ExecVarDecl(decl, globalScope);
        }
    }

    private void Step()
    {
        if (++steps > maxSteps)
        {
            throw new PixelScriptException($"PixelScript execution exceeded {maxSteps} steps");
        }
    }

    private void ExecStatements(ScriptStmt[] stmts, Scope scope)
    {
        foreach (var stmt in stmts)
        {
            ExecStmt(stmt, scope);
        }
    }

    private void ExecStmt(ScriptStmt stmt, Scope scope)
    {
        Step();
        switch (stmt)
        {
            case BlockStmt block:
                ExecStatements(block.Stmts, new Scope(scope));
                break;
            case VarDeclStmt decl:
                ExecVarDecl(decl, scope);
                break;
            case ExprStmt exprStmt:
                _ = Eval(exprStmt.Expr, scope);
                break;
            case ReturnStmt ret:
                throw new ReturnSignal(ret.Expr != null ? Eval(ret.Expr, scope) : null);
            case BreakStmt:
                throw new BreakSignal();
            case ContinueStmt:
                throw new ContinueSignal();
            case IfStmt ifStmt:
                if (ScriptValueHelper.IsTruthy(Eval(ifStmt.Cond, scope)))
                {
                    ExecStmt(ifStmt.ThenBranch, scope);
                }
                else if (ifStmt.ElseBranch != null)
                {
                    ExecStmt(ifStmt.ElseBranch, scope);
                }
                break;
            case WhileStmt whileStmt:
                while (ScriptValueHelper.IsTruthy(Eval(whileStmt.Cond, scope)))
                {
                    try
                    {
                        ExecStmt(whileStmt.Body, scope);
                    }
                    catch (ContinueSignal) { }
                    catch (BreakSignal) { break; }
                }
                break;
            case ForStmt forStmt:
            {
                var forScope = new Scope(scope);
                if (forStmt.Init != null) ExecStmt(forStmt.Init, forScope);
                while (forStmt.Cond == null || ScriptValueHelper.IsTruthy(Eval(forStmt.Cond, forScope)))
                {
                    try
                    {
                        ExecStmt(forStmt.Body, forScope);
                    }
                    catch (ContinueSignal) { }
                    catch (BreakSignal) { break; }
                    if (forStmt.Post != null) _ = Eval(forStmt.Post, forScope);
                }
                break;
            }
            case SwitchStmt sw:
            {
                long target = ScriptValueHelper.ToLong(Eval(sw.Expr, scope));
                int startIndex = -1;
                int defaultIndex = -1;
                for (int i = 0; i < sw.Cases.Length; i++)
                {
                    var c = sw.Cases[i];
                    if (c.CaseExpr == null)
                    {
                        defaultIndex = i;
                    }
                    else if (ScriptValueHelper.ToLong(Eval(c.CaseExpr, scope)) == target)
                    {
                        startIndex = i;
                        break;
                    }
                }
                int execFrom = startIndex >= 0 ? startIndex : defaultIndex;
                if (execFrom >= 0)
                {
                    try
                    {
                        for (int i = execFrom; i < sw.Cases.Length; i++)
                        {
                            ExecStatements(sw.Cases[i].Body, scope);
                        }
                    }
                    catch (BreakSignal) { }
                }
                break;
            }
        }
    }

    private void ExecVarDecl(VarDeclStmt decl, Scope scope)
    {
        foreach (var item in decl.Items)
        {
            if (item.ArrayDims.Length > 0)
            {
                int size = item.ArrayDims[0] != null
                    ? (int)ScriptValueHelper.ToLong(Eval(item.ArrayDims[0]!, scope))
                    : 0;
                if (item.InitExpr is InitListExpr list)
                {
                    int actualSize = Math.Max(size, list.Items.Length);
                    var arr = new object?[actualSize];
                    for (int i = 0; i < list.Items.Length; i++)
                    {
                        arr[i] = Eval(list.Items[i], scope);
                    }
                    scope.Define(item.Name, arr);
                }
                else
                {
                    scope.Define(item.Name, new object?[Math.Max(0, size)]);
                }
                continue;
            }

            object? initial;
            if (item.InitExpr != null)
            {
                initial = Eval(item.InitExpr, scope);
                if (decl.TypeName == "string" && initial is not ScriptString)
                {
                    initial = new ScriptString(initial);
                }
            }
            else
            {
                initial = decl.TypeName switch
                {
                    "string" => new ScriptString(),
                    "variant" => new ScriptVariant(),
                    "UtilityData" => new UtilityData(),
                    _ => 0L
                };
            }
            scope.Define(item.Name, initial);
        }
    }

    private object? Eval(ScriptExpr expr, Scope scope)
    {
        Step();
        switch (expr)
        {
            case LiteralExpr lit:
                return lit.Value;
            case IdentExpr id:
                if (scope.TryGet(id.Name, out var val)) return val;
                return 0L;
            case ScopedIdentExpr sc:
                if (enumScopes.TryGetValue(sc.ScopeName, out var enumMap) && enumMap.TryGetValue(sc.Member, out long ev))
                {
                    return ev;
                }
                return 0L;
            case InitListExpr list:
                return list.Items.Select(i => Eval(i, scope)).ToArray();
            case CastExpr cast:
                return CastValue(cast.TargetType, Eval(cast.Expr, scope));
            case TernaryExpr tern:
                return ScriptValueHelper.IsTruthy(Eval(tern.Cond, scope))
                    ? Eval(tern.TrueExpr, scope)
                    : Eval(tern.FalseExpr, scope);
            case IndexExpr idxExpr:
            {
                var target = Eval(idxExpr.Obj, scope);
                var idx = Eval(idxExpr.Index, scope);
                if (target is object?[] arr)
                {
                    int i = (int)ScriptValueHelper.ToLong(idx);
                    return i >= 0 && i < arr.Length ? arr[i] : 0L;
                }
                if (target is ScriptVariant variant)
                {
                    return variant.Get(idx ?? 0L);
                }
                return 0L;
            }
            case MemberExpr mem:
            {
                var obj = Eval(mem.Obj, scope);
                return host.InvokeMember(obj, mem.Member, []);
            }
            case CallExpr call:
                return EvalCall(call, scope);
            case UnaryExpr un:
                return EvalUnary(un, scope);
            case BinaryExpr bin:
                return EvalBinary(bin, scope);
            case AssignExpr assign:
                return EvalAssign(assign, scope);
            default:
                throw new PixelScriptException($"unsupported expression {expr.GetType().Name}");
        }
    }

    private object? EvalCall(CallExpr call, Scope scope)
    {
        var args = new object?[call.Args.Length];
        for (int i = 0; i < call.Args.Length; i++)
        {
            args[i] = Eval(call.Args[i], scope);
        }

        if (call.Callee is MemberExpr mem)
        {
            var target = Eval(mem.Obj, scope);
            return host.InvokeMember(target, mem.Member, args);
        }

        if (call.Callee is IdentExpr id)
        {
            if (program.Functions.ContainsKey(id.Name))
            {
                return Call(id.Name, args);
            }
            _ = host.TryInvokeGlobal(id.Name, args, out var hostResult);
            return hostResult;
        }

        throw new PixelScriptException("unsupported call target");
    }

    private object? EvalUnary(UnaryExpr un, Scope scope)
    {
        if (un.Op is "++" or "--")
        {
            long delta = un.Op == "++" ? 1L : -1L;
            long current = ScriptValueHelper.ToLong(Eval(un.Expr, scope));
            long updated = current + delta;
            WriteTarget(un.Expr, updated, scope);
            return un.Postfix ? current : updated;
        }

        var val = Eval(un.Expr, scope);
        return un.Op switch
        {
            "!" => !ScriptValueHelper.IsTruthy(val),
            "~" => ~ScriptValueHelper.ToLong(val),
            "+" => ScriptValueHelper.IsFloating(val) ? ScriptValueHelper.ToDouble(val) : ScriptValueHelper.ToLong(val),
            "-" => ScriptValueHelper.IsFloating(val) ? -ScriptValueHelper.ToDouble(val) : -ScriptValueHelper.ToLong(val),
            _ => val
        };
    }

    private object? EvalBinary(BinaryExpr bin, Scope scope)
    {
        if (bin.Op == "&&")
        {
            return ScriptValueHelper.IsTruthy(Eval(bin.Left, scope)) &&
                   ScriptValueHelper.IsTruthy(Eval(bin.Right, scope));
        }
        if (bin.Op == "||")
        {
            return ScriptValueHelper.IsTruthy(Eval(bin.Left, scope)) ||
                   ScriptValueHelper.IsTruthy(Eval(bin.Right, scope));
        }

        var left = Eval(bin.Left, scope);
        var right = Eval(bin.Right, scope);

        if (bin.Op == "+" && (left is string or ScriptString || right is string or ScriptString))
        {
            return (left?.ToString() ?? "") + (right?.ToString() ?? "");
        }

        if (bin.Op is "==" or "!=")
        {
            bool eq;
            if (left is string or ScriptString && right is string or ScriptString)
            {
                eq = string.Equals(left.ToString(), right.ToString(), StringComparison.Ordinal);
            }
            else if (left == null || right == null)
            {
                eq = left == null && right == null;
            }
            else if (ScriptValueHelper.IsFloating(left) || ScriptValueHelper.IsFloating(right))
            {
                eq = ScriptValueHelper.ToDouble(left).Equals(ScriptValueHelper.ToDouble(right));
            }
            else
            {
                eq = ScriptValueHelper.ToLong(left) == ScriptValueHelper.ToLong(right);
            }
            return bin.Op == "==" ? eq : !eq;
        }

        bool floating = ScriptValueHelper.IsFloating(left) || ScriptValueHelper.IsFloating(right);
        if (floating)
        {
            double l = ScriptValueHelper.ToDouble(left);
            double r = ScriptValueHelper.ToDouble(right);
            return bin.Op switch
            {
                "+" => l + r,
                "-" => l - r,
                "*" => l * r,
                "/" => r != 0.0 ? l / r : 0.0,
                "<" => l < r,
                "<=" => l <= r,
                ">" => l > r,
                ">=" => l >= r,
                _ => 0.0
            };
        }

        long li = ScriptValueHelper.ToLong(left);
        long ri = ScriptValueHelper.ToLong(right);
        return bin.Op switch
        {
            "+" => li + ri,
            "-" => li - ri,
            "*" => li * ri,
            "/" => ri != 0 ? li / ri : 0L,
            "%" => ri != 0 ? li % ri : 0L,
            "<<" => li << (int)ri,
            ">>" => li >> (int)ri,
            "&" => li & ri,
            "|" => li | ri,
            "^" => li ^ ri,
            "<" => li < ri,
            "<=" => li <= ri,
            ">" => li > ri,
            ">=" => li >= ri,
            _ => 0L
        };
    }

    private object? EvalAssign(AssignExpr assign, Scope scope)
    {
        var rhs = Eval(assign.Value, scope);
        if (assign.Op == "=")
        {
            var cur = ReadExisting(assign.Target, scope);
            if (cur is ScriptString ss)
            {
                ss.Assign(rhs);
                return ss;
            }
            WriteTarget(assign.Target, rhs, scope);
            return rhs;
        }

        var current = ReadExisting(assign.Target, scope);
        if (assign.Op == "+=" && current is ScriptString str)
        {
            str.Append(rhs);
            return str;
        }

        string baseOp = assign.Op[..^1];
        object? computed = EvalBinaryValue(baseOp, current, rhs);
        WriteTarget(assign.Target, computed, scope);
        return computed;
    }

    private static object? EvalBinaryValue(string op, object? left, object? right)
    {
        if (ScriptValueHelper.IsFloating(left) || ScriptValueHelper.IsFloating(right))
        {
            double l = ScriptValueHelper.ToDouble(left);
            double r = ScriptValueHelper.ToDouble(right);
            return op switch
            {
                "+" => l + r,
                "-" => l - r,
                "*" => l * r,
                "/" => r != 0 ? l / r : 0.0,
                _ => l
            };
        }
        long li = ScriptValueHelper.ToLong(left);
        long ri = ScriptValueHelper.ToLong(right);
        return op switch
        {
            "+" => li + ri,
            "-" => li - ri,
            "*" => li * ri,
            "/" => ri != 0 ? li / ri : 0L,
            "%" => ri != 0 ? li % ri : 0L,
            "&" => li & ri,
            "|" => li | ri,
            "^" => li ^ ri,
            _ => li
        };
    }

    private object? ReadExisting(ScriptExpr target, Scope scope) => target switch
    {
        IdentExpr id => scope.TryGet(id.Name, out var v) ? v : 0L,
        IndexExpr idx => Eval(idx, scope),
        _ => 0L
    };

    private void WriteTarget(ScriptExpr target, object? value, Scope scope)
    {
        switch (target)
        {
            case IdentExpr id:
                if (!scope.TrySet(id.Name, value))
                {
                    scope.Define(id.Name, value);
                }
                break;
            case IndexExpr idxExpr:
            {
                var container = Eval(idxExpr.Obj, scope);
                var idx = Eval(idxExpr.Index, scope);
                if (container is object?[] arr)
                {
                    int i = (int)ScriptValueHelper.ToLong(idx);
                    if (i >= 0 && i < arr.Length) arr[i] = value;
                }
                else if (container is ScriptVariant variant)
                {
                    variant.Set(idx ?? 0L, value);
                }
                break;
            }
            default:
                throw new PixelScriptException($"invalid assignment target {target.GetType().Name}");
        }
    }

    private static object? CastValue(string targetType, object? value) => targetType switch
    {
        "float" or "double" => ScriptValueHelper.ToDouble(value),
        "bool" => ScriptValueHelper.IsTruthy(value),
        "string" => value is ScriptString s ? s : new ScriptString(value),
        _ => ScriptValueHelper.ToLong(value)
    };
}
