namespace XunXian.Scripting.Compiler;

public sealed record ScriptParam(string TypeName, string Name, bool IsRef = false, bool IsPtr = false);

public sealed record VarDeclItem(
    string Name,
    ScriptExpr? InitExpr,
    bool IsRef,
    bool IsPtr,
    ScriptExpr?[] ArrayDims);

public sealed record EnumDef(string? Name, (string Name, ScriptExpr? ValueExpr)[] Entries);

public abstract record ScriptStmt;
public sealed record VarDeclStmt(string TypeName, VarDeclItem[] Items) : ScriptStmt;
public sealed record BlockStmt(ScriptStmt[] Stmts) : ScriptStmt;
public sealed record IfStmt(ScriptExpr Cond, ScriptStmt ThenBranch, ScriptStmt? ElseBranch = null) : ScriptStmt;
public sealed record SwitchCase(ScriptExpr? CaseExpr, ScriptStmt[] Body);
public sealed record SwitchStmt(ScriptExpr Expr, SwitchCase[] Cases) : ScriptStmt;
public sealed record WhileStmt(ScriptExpr Cond, ScriptStmt Body) : ScriptStmt;
public sealed record ForStmt(ScriptStmt? Init, ScriptExpr? Cond, ScriptExpr? Post, ScriptStmt Body) : ScriptStmt;
public sealed record ReturnStmt(ScriptExpr? Expr = null) : ScriptStmt;
public sealed record BreakStmt : ScriptStmt;
public sealed record ContinueStmt : ScriptStmt;
public sealed record ExprStmt(ScriptExpr Expr) : ScriptStmt;

public abstract record ScriptExpr;
public sealed record LiteralExpr(object? Value) : ScriptExpr;
public sealed record IdentExpr(string Name) : ScriptExpr;
public sealed record ScopedIdentExpr(string ScopeName, string Member) : ScriptExpr;
public sealed record InitListExpr(ScriptExpr[] Items) : ScriptExpr;
public sealed record UnaryExpr(string Op, ScriptExpr Expr, bool Postfix = false) : ScriptExpr;
public sealed record CastExpr(string TargetType, ScriptExpr Expr) : ScriptExpr;
public sealed record BinaryExpr(string Op, ScriptExpr Left, ScriptExpr Right) : ScriptExpr;
public sealed record AssignExpr(string Op, ScriptExpr Target, ScriptExpr Value) : ScriptExpr;
public sealed record TernaryExpr(ScriptExpr Cond, ScriptExpr TrueExpr, ScriptExpr FalseExpr) : ScriptExpr;
public sealed record CallExpr(ScriptExpr Callee, ScriptExpr[] Args) : ScriptExpr;
public sealed record MemberExpr(ScriptExpr Obj, string Member, bool IsArrow = false) : ScriptExpr;
public sealed record IndexExpr(ScriptExpr Obj, ScriptExpr Index) : ScriptExpr;

public sealed record FunctionDef(
    string ReturnType,
    string Name,
    ScriptParam[] Params,
    ScriptStmt[] Body,
    bool ReturnRef = false);

public sealed class PixelProgram
{
    public List<EnumDef> Enums { get; } = [];
    public List<VarDeclStmt> Globals { get; } = [];
    public Dictionary<string, FunctionDef> Functions { get; } = new(StringComparer.Ordinal);
}
